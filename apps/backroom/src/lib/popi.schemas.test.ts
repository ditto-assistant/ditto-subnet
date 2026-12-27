import { describe, expect, it } from 'vitest'
import { decidePopiRewardInputSchema } from './popi.schemas'

const base = {
  evaluationId: '11111111-1111-4111-8111-111111111111',
  reason: 'Owner decided after the trial',
  confirmation: 'phrase',
}
const publicReason = 'Too little room for a clear gain'

describe('decidePopiRewardInputSchema', () => {
  it.each([
    ['decline', publicReason, true],
    ['decline', undefined, false],
    ['undo', undefined, true],
    ['undo', publicReason, false],
  ])('%s with public reason %s is valid: %s', (action, given, valid) => {
    const input = { ...base, action, ...(given ? { publicReason: given } : {}) }
    expect(decidePopiRewardInputSchema.safeParse(input).success).toBe(valid)
  })
})
