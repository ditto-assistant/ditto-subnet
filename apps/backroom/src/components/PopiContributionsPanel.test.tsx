// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { type ContributionPreview, contributionSchema } from '../lib/popi-contributions.schemas'
import { PopiContributionsPanel } from './PopiContributionsPanel'

const page = { items: [], count: 0, limit: 200, offset: 0 }
const preview: ContributionPreview = {
  as_of: '2026-12-27T00:00:00Z',
  label: 'Preview, not paid',
  notice: 'This bucket pays nothing.',
  registration_notice: 'PoPI pays only hotkeys registered on SN118.',
  paid_share_bps: 0,
  preview_share_bps: 500,
  policy_owner_confirmed: false,
  agreement_published: false,
  target_repos: ['ditto-assistant/ditto-subnet'],
  hold_days: 7,
  max_active_credits_per_person: 12,
  target_active_credits: 4,
  tier_credits: { T1: 1, T2: 3, T3: 8 },
  open_tasks: 0,
  awaiting_tier: 0,
  entries: [
    {
      pr_url: 'https://github.com/ditto-assistant/ditto-subnet/pull/7',
      pr_number: 7,
      github_login: 'dev',
      task_slug: 'fix-one',
      task_title: 'Fix one',
      tier: 'T2',
      tier_basis: 'proposed',
      status: 'blocked',
      blockers: [],
      checked_at: '2026-12-27T00:00:00Z',
      merged_at: '2026-12-19T00:00:00Z',
      hotkey: '5F',
      hotkey_registered: false,
      active_credit: 3,
      counted_credit: 3,
      would_have_received_share: 0.0375,
    },
  ],
}

describe('PopiContributionsPanel', () => {
  afterEach(cleanup)

  it('labels the numbers as unpaid and shows what blocks them', () => {
    const { container } = render(
      <PopiContributionsPanel preview={preview} contributions={page} tasks={page} />,
    )
    expect(screen.getByText('Preview, not paid')).toBeTruthy()
    expect(screen.getByText(/no contributor agreement is published/)).toBeTruthy()
    expect(screen.getByText(/pending owner confirmation/)).toBeTruthy()
    expect(screen.getByText('Hotkey not registered on SN118')).toBeTruthy()
    expect(screen.getByText('3.75% of PoPI')).toBeTruthy()
    expect(container.textContent?.toLowerCase()).not.toContain('earned')
  })

  it('says why a receipt needs a person and that one has to decide', () => {
    const item = contributionSchema.parse({
      contribution_id: 'c',
      task: {
        task_id: 't',
        repo: 'ditto-assistant/ditto-subnet',
        issue_number: 1,
        issue_url: 'https://github.com/ditto-assistant/ditto-subnet/issues/1',
        slug: 'fix-one',
        title: 'Fix one',
        scope: 'Scope.',
        acceptance_evidence: 'A test.',
        max_tier: 'T2',
        task_digest: 'd',
        published_at: '2026-12-10T00:00:00Z',
      },
      repo: 'ditto-assistant/ditto-subnet',
      pr_number: 7,
      pr_url: 'https://github.com/ditto-assistant/ditto-subnet/pull/7',
      github_user_id: 1,
      github_login: 'dev',
      pr_created_at: '2026-12-11T00:00:00Z',
      registered_by: 'operator@example.com',
      registered_at: '2026-12-11T00:00:00Z',
      approval: {
        rejected: false,
        ditto_review_counts: true,
        human_approvals: 1,
        human_approvals_required: 1,
        rule: 'One person.',
        approved: true,
      },
      decisions: [],
      receipt_id: 'r',
      receipt_revoked: false,
      receipt_needs_review: true,
      attention: [{ code: 'reverted', message: 'A later commit reverted it.' }],
    })
    render(
      <PopiContributionsPanel
        preview={preview}
        contributions={{ ...page, items: [item], count: 1 }}
        tasks={page}
      />,
    )
    const alert = screen.getByRole('alert')
    expect(alert.textContent).toContain('Review it for revocation')
    expect(alert.textContent).toContain('A later commit reverted it.')
  })

  it('does not pass off an unknown registration as a registered hotkey', () => {
    const show = (hotkey: string | null, registered: boolean | null) => {
      cleanup()
      const entries = [{ ...preview.entries[0], hotkey, hotkey_registered: registered }]
      render(
        <PopiContributionsPanel
          preview={{ ...preview, entries }}
          contributions={page}
          tasks={page}
        />,
      )
      return screen.queryByText('Could not check SN118 registration')
    }
    expect(show('5F', null)).toBeTruthy()
    expect(show('5F', true)).toBeNull()
    // Without a linked hotkey the blocker already says what is missing.
    expect(show(null, null)).toBeNull()
  })
})
