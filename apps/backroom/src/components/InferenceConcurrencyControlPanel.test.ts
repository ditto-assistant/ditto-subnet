import { describe, expect, it } from 'vitest'
import { dollars } from './InferenceConcurrencyControlPanel'

describe('dollars', () => {
  it('renders a micro-USD amount exactly, never rounding a set value to zero', () => {
    expect(dollars(null)).toBe('none')
    expect(dollars(1)).toBe('$0.000001')
    expect(dollars(1_500)).toBe('$0.0015')
    expect(dollars(10_000)).toBe('$0.01')
    expect(dollars(500_000)).toBe('$0.50')
    expect(dollars(2_000_000)).toBe('$2.00')
    expect(dollars(1_234_567)).toBe('$1.234567')
  })
})
