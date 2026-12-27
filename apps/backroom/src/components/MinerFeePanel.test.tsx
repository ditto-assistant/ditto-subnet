// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { minerFeeSummarySchema } from '../lib/miner-fees'
import { MinerFeePanel } from './MinerFeePanel'

afterEach(cleanup)

describe('MinerFeePanel', () => {
  it('keeps canonical TAO separate from partial historical USD coverage', () => {
    render(
      <MinerFeePanel
        summary={{
          generated_at: '2026-07-22T00:00:00Z',
          payment_address: '5PaymentAddress',
          paid_submissions: 367,
          gross_amount_rao: 13_031_465_759,
          priced_submissions: 2,
          unpriced_submissions: 365,
          gross_value_usd: 10,
          unique_paying_coldkeys: 42,
          first_payment_at: '2026-07-13T23:14:48Z',
          last_payment_at: '2026-07-21T23:52:12Z',
          recent_days: [
            {
              date: '2026-07-21',
              paid_submissions: 2,
              gross_amount_rao: 40_000_000,
              priced_submissions: 2,
              gross_value_usd: 10,
            },
          ],
          readmission: {
            admitted: 3,
            admitted_amount_rao: 225_000_000,
            credit_funded: 1,
            credited: 1,
            credited_amount_rao: 75_000_000,
            upload_readmissions: 2,
            upload_readmission_amount_rao: 150_000_000,
          },
          address_history: [
            {
              payment_address: '5PreviousAddress',
              is_current: false,
              paid_submissions: 365,
              gross_amount_rao: 12_991_465_759,
              readmissions: 17,
              readmission_amount_rao: 75_000_000,
              first_payment_at: '2026-07-13T23:14:48Z',
              last_payment_at: '2026-07-20T00:00:00Z',
            },
          ],
        }}
      />,
    )

    expect(screen.getByText('13.031465759 TAO')).toBeTruthy()
    expect(screen.getAllByText('$10.00')).toHaveLength(2)
    expect(screen.getByText(/365 legacy payments are unpriced/)).toBeTruthy()
    expect(screen.getByText('5PaymentAddress')).toBeTruthy()
    expect(screen.getByLabelText('Readmission fees').textContent).toContain(
      '3 paid readmissions',
    )
    expect(screen.getByText('2/2')).toBeTruthy()
    const row = screen.getByText('5PreviousAddress').closest('tr')
    const cells = [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent)
    expect(cells.slice(1, 5)).toEqual(['365', '12.991465759', '17', '0.075'])
  })

  it('reads an older Platform summary and shows a failed export', async () => {
    const summary = minerFeeSummarySchema.parse({
      generated_at: '2026-09-13T00:00:00Z', payment_address: '5Current',
      paid_submissions: 0, gross_amount_rao: 0, priced_submissions: 0,
      unpriced_submissions: 0, gross_value_usd: '0', unique_paying_coldkeys: 0,
      first_payment_at: null, last_payment_at: null, recent_days: [],
    })
    const onExport = vi.fn().mockRejectedValue(new Error('Export unavailable'))
    render(<MinerFeePanel summary={summary} onExport={onExport} />)
    expect(screen.getByText(/does not report fees per address/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Export all payments/ }))
    expect((await screen.findByRole('alert')).textContent).toBe('Export unavailable')
    expect(onExport).toHaveBeenCalledTimes(1)
  })
})
