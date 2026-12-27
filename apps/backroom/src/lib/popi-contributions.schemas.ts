import { z } from 'zod'
import { councilVoteInputSchema } from './popi.schemas'

// Merged-contribution PoPI. Mirrors
// apps/platform/ditto/api_models/popi_contributions.py. Platform reads every
// fact about a pull request from GitHub and stays authoritative on the rules.

const tier = z.enum(['T1', 'T2', 'T3'])
const status = z.enum(['blocked', 'waiting', 'ready'])
const note = z.object({ code: z.string(), message: z.string() })

export const contributionTaskSchema = z.object({
  task_id: z.string(),
  repo: z.string(),
  issue_number: z.number().int(),
  issue_url: z.string(),
  slug: z.string(),
  title: z.string(),
  scope: z.string(),
  acceptance_evidence: z.string(),
  max_tier: tier,
  task_digest: z.string(),
  published_at: z.string(),
  closed_at: z.string().nullable().optional(),
})

export const contributionTaskPageSchema = z.object({
  items: z.array(contributionTaskSchema),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const contributionSchema = z.object({
  contribution_id: z.string(),
  task: contributionTaskSchema,
  repo: z.string(),
  pr_number: z.number().int(),
  pr_url: z.string(),
  github_user_id: z.number().int(),
  github_login: z.string(),
  pr_created_at: z.string(),
  registered_by: z.string(),
  registered_at: z.string(),
  latest_check: z
    .object({
      check_id: z.string(),
      checked_at: z.string(),
      status,
      blockers: z.array(note),
      flags: z.array(note),
      merged_at: z.string().nullable().optional(),
      hold_ends_at: z.string().nullable().optional(),
      merge_commit_sha: z.string().nullable().optional(),
      merged_head_sha: z.string().nullable().optional(),
      ditto_approved: z.boolean(),
      reverted: z.boolean(),
      hotkey: z.string().nullable().optional(),
      coldkey: z.string().nullable().optional(),
      evidence: z.record(z.string(), z.json()),
      evidence_sha256: z.string(),
    })
    .nullable()
    .optional(),
  approval: z.object({
    rejected: z.boolean(),
    proposed_tier: tier.nullable().optional(),
    ditto_review_counts: z.boolean(),
    human_approvals: z.number().int(),
    human_approvals_required: z.number().int(),
    rule: z.string(),
    approved: z.boolean(),
  }),
  decisions: z.array(z.record(z.string(), z.json())),
  receipt_id: z.string().nullable().optional(),
  receipt_revoked: z.boolean(),
  receipt_needs_review: z.boolean(),
  // Older Platform builds do not send it.
  attention: z.array(note).default([]),
})

export const contributionPageSchema = z.object({
  items: z.array(contributionSchema),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const contributionPreviewSchema = z.object({
  as_of: z.string(),
  label: z.string(),
  notice: z.string(),
  registration_notice: z.string(),
  paid_share_bps: z.number().int(),
  preview_share_bps: z.number().int(),
  policy_owner_confirmed: z.boolean(),
  agreement_published: z.boolean(),
  target_repos: z.array(z.string()),
  hold_days: z.number().int(),
  max_active_credits_per_person: z.number(),
  target_active_credits: z.number(),
  tier_credits: z.record(z.string(), z.number()),
  open_tasks: z.number().int(),
  awaiting_tier: z.number().int(),
  entries: z.array(
    z.object({
      pr_url: z.string(),
      pr_number: z.number().int(),
      github_login: z.string(),
      task_slug: z.string(),
      task_title: z.string(),
      tier,
      tier_basis: z.enum(['proposed', 'approved', 'receipt']),
      status,
      blockers: z.array(note),
      checked_at: z.string(),
      merged_at: z.string(),
      hold_ends_at: z.string().nullable().optional(),
      hotkey: z.string().nullable().optional(),
      hotkey_registered: z.boolean().nullable().optional(),
      active_credit: z.number(),
      counted_credit: z.number(),
      would_have_received_share: z.number(),
    }),
  ),
})

export type ContributionPage = z.infer<typeof contributionPageSchema>
export type ContributionTaskPage = z.infer<typeof contributionTaskPageSchema>
export type ContributionPreview = z.infer<typeof contributionPreviewSchema>

export const contributionPreviewInputSchema = z.object({}).strict()

export const listContributionsInputSchema = z
  .object({
    limit: z.number().int().min(1).max(200).default(20),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const listContributionTasksInputSchema = listContributionsInputSchema

export const publishContributionTaskInputSchema = z
  .object({
    repo: z.string().max(200),
    issueNumber: z.number().int().min(1),
    slug: z.string().max(96),
    title: z.string().min(1).max(200),
    scope: z.string().min(1).max(4000),
    acceptanceEvidence: z.string().min(1).max(4000),
    maxTier: tier,
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(160),
  })
  .strict()

export const closeContributionTaskInputSchema = z
  .object({ taskId: z.string().uuid(), reason: z.string().min(8) })
  .strict()

export const registerContributionInputSchema = z
  .object({ taskId: z.string().uuid(), prNumber: z.number().int().min(1) })
  .strict()

export const checkContributionInputSchema = z
  .object({ contributionId: z.string().uuid() })
  .strict()

// The verdict only: a contribution's votes carry no billing telemetry.
const voteInputSchema = councilVoteInputSchema.pick({
  model_family: true,
  model_id: true,
  verdict: true,
  novelty: true,
  generalizability: true,
  product_fit: true,
  impact_tier: true,
  rationale: true,
})

export const decideContributionInputSchema = z
  .object({
    contributionId: z.string().uuid(),
    checkId: z.string().uuid(),
    kind: z.enum(['propose_tier', 'approve', 'reject']),
    tier: tier.optional(),
    reason: z.string().min(8),
    councilVotes: z.array(voteInputSchema).min(2).max(9).optional(),
  })
  .strict()

export const mintContributionInputSchema = z
  .object({
    contributionId: z.string().uuid(),
    tier,
    confirmation: z.string().min(1).max(160),
  })
  .strict()
