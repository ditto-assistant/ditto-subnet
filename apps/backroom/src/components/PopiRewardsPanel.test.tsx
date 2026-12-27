// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  mintPopiReceiptInputSchema,
  popiReadyToRewardPageSchema,
  type PopiReadyToRewardPage,
} from '../lib/popi.schemas'
import { PopiRewardsPanel } from './PopiRewardsPanel'

const listMock = vi.fn()
const mintMock = vi.fn()

vi.mock('@tanstack/react-start', () => ({ useServerFn: (value: unknown) => value }))
vi.mock('../server/admin.functions', () => ({
  listPopiReadyToReward: (input: unknown) => listMock(input),
  mintPopiReceipt: (input: unknown) => mintMock(input),
}))

const page: PopiReadyToRewardPage = {
  items: [
    {
      evaluation_id: '11111111-2222-4333-8444-555555555555',
      evaluated_at: '2026-12-26T00:00:00Z',
      impact: {
        impact_record_id: '21111111-2222-4333-8444-555555555555',
        metric: 'answer_correctness',
        sample_size: 2000,
        off_value: 0.7,
        on_value: 0.74,
        effect: 0.04,
        interval_low: 0.02,
        interval_high: 0.06,
        label: 'Measured gain',
        outcome_detail: 'the interval is entirely above zero',
      },
      mint_request: {
        track: 'agent',
        miner_coldkey: 'ck',
        miner_hotkey: 'hk',
        submission_id: 'sub-one',
        source_sha256: 'a'.repeat(64),
        feature_slug: 'feature-one',
        feature_title: 'Feature one',
        feature_summary: 'Links records by time.',
        council_verdict: { consensus: 'human_override', votes: [] },
      },
      confirmation: 'MINT POPI RECEIPT feature-one',
    },
  ],
  count: 1,
  limit: 50,
  offset: 0,
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('PopiRewardsPanel', () => {
  it('mints only after the tier is set and the exact phrase is typed', async () => {
    mintMock.mockResolvedValue({ receipt_id: 'rcpt-1' })
    render(<PopiRewardsPanel initialPage={page} readOnly={false} />)
    expect(screen.getByText(/\+4\.0 points, interval 2\.0 to 6\.0/)).toBeTruthy()

    const button = screen.getByRole('button', { name: 'Mint receipt' }) as HTMLButtonElement
    const phrase = screen.getByLabelText(/to confirm/)
    fireEvent.change(phrase, { target: { value: 'MINT POPI RECEIPT feature-one' } })
    expect(button.disabled).toBe(true)
    fireEvent.change(screen.getByLabelText('Tier'), { target: { value: 'T2' } })
    expect(button.disabled).toBe(false)
    fireEvent.change(phrase, { target: { value: 'mint popi receipt feature-one' } })
    expect(button.disabled).toBe(true)
    fireEvent.change(phrase, { target: { value: 'MINT POPI RECEIPT feature-one' } })
    fireEvent.click(button)

    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('rcpt-1'))
    const sent = mintMock.mock.calls[0]![0].data
    expect(mintPopiReceiptInputSchema.parse(sent)).toMatchObject({ impact_tier: 'T2' })
    expect(sent).not.toHaveProperty('shipped_at')
    expect(screen.getByText(/Nothing is ready/)).toBeTruthy()
  })

  it('does not let a read-only operator mint', () => {
    render(<PopiRewardsPanel initialPage={page} readOnly />)
    expect(
      (screen.getByRole('button', { name: 'Mint receipt' }) as HTMLButtonElement).disabled,
    ).toBe(true)
    expect((screen.getByLabelText('Title') as HTMLInputElement).disabled).toBe(true)
  })

  it('removes a minted card even when the list was refreshed meanwhile', async () => {
    const item = page.items[0]!
    const withNulls = {
      ...page,
      items: [
        {
          ...item,
          catalog_state: null,
          mint_request: { ...item.mint_request, impact_tier: null },
        },
      ],
    }
    listMock.mockResolvedValue(popiReadyToRewardPageSchema.parse(withNulls))
    let finish: (value: { receipt_id: string }) => void = () => undefined
    mintMock.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    render(<PopiRewardsPanel initialPage={page} readOnly={false} />)
    fireEvent.change(screen.getByLabelText('Tier'), { target: { value: 'T2' } })
    fireEvent.change(screen.getByLabelText(/to confirm/), {
      target: { value: 'MINT POPI RECEIPT feature-one' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Mint receipt' }))
    const refresh = screen.getByRole('button', { name: 'Refresh' }) as HTMLButtonElement
    fireEvent.click(refresh)
    await waitFor(() => expect(refresh.disabled).toBe(false))
    finish({ receipt_id: 'rcpt-1' })
    expect(await screen.findByText(/Nothing is ready/)).toBeTruthy()
  })

  it('keeps the refreshed count when the minted item is already gone', async () => {
    listMock.mockResolvedValue({ ...page, items: [], count: 4 })
    let finish: (value: { receipt_id: string }) => void = () => undefined
    mintMock.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    render(<PopiRewardsPanel initialPage={{ ...page, count: 5 }} readOnly={false} />)
    fireEvent.change(screen.getByLabelText('Tier'), { target: { value: 'T2' } })
    fireEvent.change(screen.getByLabelText(/to confirm/), {
      target: { value: 'MINT POPI RECEIPT feature-one' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Mint receipt' }))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(await screen.findByText(/^4 ready/)).toBeTruthy()
    finish({ receipt_id: 'rcpt-1' })
    expect(await screen.findByRole('status')).toBeTruthy()
    expect(screen.getByText(/^4 ready/)).toBeTruthy()
  })
})
