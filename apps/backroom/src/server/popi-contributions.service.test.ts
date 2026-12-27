import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  checkContribution,
  decideContribution,
  fetchContributionPreview,
  mintContribution,
  publishContributionTask,
} from './popi-contributions.service'

const request = vi.fn()
vi.mock('./ditto.server', () => ({
  platformAdminRequest: (path: string, options?: unknown) => request(path, options),
}))

const ID = '3f0c5a52-6c4e-4f0e-9a51-0d6b9f7c1a11'
const CHECK = '3f0c5a52-6c4e-4f0e-9a51-0d6b9f7c1a12'
const ACTOR = 'operator@example.com'
const ADMIN = '/api/v1/admin/popi/contributions'

const task = {
  task_id: ID,
  repo: 'ditto-assistant/ditto-subnet',
  issue_number: 1,
  issue_url: 'https://github.com/ditto-assistant/ditto-subnet/issues/1',
  slug: 'fix-one',
  title: 'Fix one',
  scope: 'Scope.',
  acceptance_evidence: 'A test.',
  max_tier: 'T2',
  task_digest: 'a'.repeat(64),
  published_at: '2026-12-27T00:00:00Z',
}
const contribution = {
  contribution_id: ID,
  task,
  repo: task.repo,
  pr_number: 7,
  pr_url: 'https://github.com/ditto-assistant/ditto-subnet/pull/7',
  github_user_id: 1,
  github_login: 'dev',
  pr_created_at: '2026-12-27T01:00:00Z',
  registered_by: ACTOR,
  registered_at: '2026-12-27T02:00:00Z',
  latest_check: null,
  approval: {
    rejected: false,
    ditto_review_counts: false,
    human_approvals: 0,
    human_approvals_required: 2,
    rule: 'Two people.',
    approved: false,
  },
  decisions: [],
  receipt_revoked: false,
  receipt_needs_review: false,
}

describe('merged contribution service', () => {
  beforeEach(() => request.mockReset())

  it('sends every write with the operator proof of the signed-in person', async () => {
    request.mockResolvedValueOnce(task).mockResolvedValue(contribution)
    await publishContributionTask(
      {
        repo: task.repo,
        issueNumber: 1,
        slug: 'fix-one',
        title: 'Fix one',
        scope: 'Scope.',
        acceptanceEvidence: 'A test.',
        maxTier: 'T2',
        reason: 'Wanted by miners',
        confirmation: 'PUBLISH CONTRIBUTION TASK fix-one',
      },
      ACTOR,
    )
    await checkContribution({ contributionId: ID }, ACTOR)
    await decideContribution(
      { contributionId: ID, checkId: CHECK, kind: 'reject', reason: 'Out of scope' },
      ACTOR,
    )
    await mintContribution(
      { contributionId: ID, tier: 'T1', confirmation: 'MINT CONTRIBUTION RECEIPT fix-one' },
      ACTOR,
    )
    expect(request.mock.calls.map(([path]) => path)).toEqual([
      `${ADMIN}/tasks`,
      `${ADMIN}/${ID}/check`,
      `${ADMIN}/${ID}/decisions`,
      `${ADMIN}/${ID}/mint`,
    ])
    for (const [, options] of request.mock.calls) {
      expect(options).toMatchObject({ method: 'POST', actor: ACTOR, operatorProof: true })
    }
    expect(request.mock.calls[2][1].body).toEqual({
      check_id: CHECK,
      kind: 'reject',
      reason: 'Out of scope',
    })
  })

  it('never lets a caller state the payee or the merge', async () => {
    for (const extra of [{ hotkey: '5F' }, { mergedAt: '2026-12-01' }]) {
      await expect(
        mintContribution(
          { contributionId: ID, tier: 'T1', confirmation: 'MINT', ...extra },
          ACTOR,
        ),
      ).rejects.toThrow()
    }
    expect(request).not.toHaveBeenCalled()
  })

  it('reads the preview from the uncached admin route', async () => {
    request.mockResolvedValue({ label: 'incomplete' })
    await expect(fetchContributionPreview()).rejects.toThrow()
    expect(request).toHaveBeenCalledWith(`${ADMIN}/preview`, undefined)
  })
})
