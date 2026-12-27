import type { z } from 'zod'
import {
  bountyApprovalInputSchema,
  bountyAppealDecisionInputSchema,
  bountyAwardInputSchema,
  bountyBoardInputSchema,
  bountyBoardSchema,
  bountyClaimInputSchema,
  bountyClaimSchema,
  bountyDispatchInputSchema,
  bountyEvaluationDecisionInputSchema,
  bountyEvaluationDecisionSchema,
  bountyEvaluationEntryInputSchema,
  bountyEvaluationEntrySchema,
  bountyFactInputSchema,
  bountyIdInputSchema,
  bountyObligationSchema,
  bountyOperatorSchema,
  bountyPauseInputSchema,
  bountyPayoutPolicyInputSchema,
  bountyPayoutPolicyReadInputSchema,
  bountyPayoutPolicySchema,
  bountyPreviewInputSchema,
  bountyPreviewSchema,
  bountyPublishInputSchema,
  bountyQueueInputSchema,
  bountyQueueSchema,
  bountyReassignInputSchema,
  bountyReconcileInputSchema,
  bountyReviewInputSchema,
  bountyRevisionSchema,
  bountySlotInputSchema,
  bountySummarySchema,
} from '../lib/bounty.schemas'
import { PlatformAdminError, platformAdminRequest } from './ditto.server'
import { platformAdminWrite, type ReadBack, type WriteOutcome } from './platform-write'

// Build-bounty operator tools (#2942). Reads are plain admin GETs. Every write
// goes through platformAdminWrite with a read-back of the exact record it
// would create, so an uncertain outcome is settled honestly: committed,
// nothing applied, or unknown with "retry with the same input".

type Claim = z.infer<typeof bountyClaimSchema>
type Operator = z.infer<typeof bountyOperatorSchema>
type Obligation = z.infer<typeof bountyObligationSchema>

const ADMIN = '/api/v1/admin/bounties'

function settled<T>(outcome: WriteOutcome<T>, what: string): T {
  if (outcome.state === 'committed') return outcome.value
  // The Platform failure stays the cause, so its kind is still readable.
  throw new Error(`${what} may have committed (${outcome.reason}). Retry with the same input: an applied write is returned, not repeated.`, {
    cause: outcome.cause,
  })
}

function parsed<T>(schema: z.ZodType<T>) {
  return (payload: unknown) => schema.safeParse(payload).data ?? null
}

export async function fetchBountyBoard(rawInput: unknown = {}) {
  const input = bountyBoardInputSchema.parse(rawInput)
  const query = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  if (input.repo) query.set('repo', input.repo)
  if (input.issue) query.set('issue', String(input.issue))
  return bountyBoardSchema.parse(await platformAdminRequest(`/api/v1/public/bounties?${query}`))
}

export async function fetchBounty(rawInput: unknown) {
  const input = bountyIdInputSchema.parse(rawInput)
  return bountyOperatorSchema.parse(await platformAdminRequest(`${ADMIN}/${input.bountyId}`))
}

export async function fetchBountyClaim(rawInput: unknown) {
  const input = bountyClaimInputSchema.parse(rawInput)
  return bountyClaimSchema.parse(await platformAdminRequest(`/api/v1/bounties/claims/${input.claimId}`))
}

export async function fetchBountyQueue(rawInput: unknown) {
  const input = bountyQueueInputSchema.parse(rawInput)
  // A filter the chosen queue cannot apply is refused, never silently dropped.
  if (input.queue !== 'settlement' && input.state) throw new Error('state filters only the settlement queue')
  if (input.queue !== 'reviews' && input.overdueOnly) throw new Error('overdueOnly filters only the reviews queue')
  const query = new URLSearchParams()
  if (input.overdueOnly) query.set('overdue_only', 'true')
  if (input.state) query.set('state', input.state)
  const path = `${ADMIN}/queue/${input.queue}`
  // toString, not size: an empty query is the same on every runtime.
  const filters = query.toString()
  return bountyQueueSchema.parse(await platformAdminRequest(filters ? `${path}?${filters}` : path))
}

export async function fetchBountyPayoutPolicy(rawInput: unknown = {}) {
  const input = bountyPayoutPolicyReadInputSchema.parse(rawInput)
  const query = input.revision === undefined ? '' : `?revision=${input.revision}`
  try {
    return bountyPayoutPolicySchema.parse(await platformAdminRequest(`${ADMIN}/payout-policy${query}`))
  } catch (error) {
    // No revision yet, or not that one yet, is a state, not a failure.
    if (error instanceof PlatformAdminError && error.status === 404) return null
    throw error
  }
}

function previewBody(input: z.infer<typeof bountyPreviewInputSchema>) {
  return { repo: input.repo, issue: input.issue, expected_revision: input.expectedRevision, terms: input.terms }
}

/** The exact digest, phrase and refusals for a revision. Writes nothing. */
export async function previewBountyRevision(actor: string, rawInput: unknown) {
  const input = bountyPreviewInputSchema.parse(rawInput)
  return bountyPreviewSchema.parse(
    await platformAdminRequest(`${ADMIN}/preview`, { method: 'POST', actor, body: previewBody(input) }),
  )
}

/** The operator view of `repo#issue`, or null before its first publication.
 *
 * Read through the admin route, never the public board: Platform caches the
 * board, so a copy from before a publication would hide the write it made.
 */
async function bountyByIssue(repo: string, issue: number) {
  const query = new URLSearchParams({ repo, issue: String(issue) })
  try {
    return bountyOperatorSchema.parse(await platformAdminRequest(`${ADMIN}?${query}`))
  } catch (error) {
    if (error instanceof PlatformAdminError && error.status === 404) return null
    throw error
  }
}

export async function publishBountyRevision(actor: string, rawInput: unknown) {
  const input = bountyPublishInputSchema.parse(rawInput)
  const target = input.expectedRevision + 1
  // The confirmation names the digest it commits to: its last word.
  const digest = input.confirmation.trim().split(/\s+/).at(-1) ?? ''
  const outcome = await platformAdminWrite(`${ADMIN}/revisions`, {
    actor,
    operatorProof: true,
    body: { ...previewBody(input), reviewer_actor: input.reviewerActor, reason: input.reason, confirmation: input.confirmation },
  }, {
    parse: parsed(bountyRevisionSchema),
    readBack: async (): Promise<ReadBack<z.infer<typeof bountyRevisionSchema>>> => {
      const view = await bountyByIssue(input.repo, input.issue)
      const row = view?.revisions.find((item) => item.revision === target)
      if (!row) return { state: 'absent' }
      // Every field this write sets, the reviewer it binds included.
      if (
        row.spec_digest === digest && row.actor === actor.trim() && row.reason === input.reason &&
        row.reviewer_actor === input.reviewerActor.trim()
      ) {
        return { state: 'applied', value: row }
      }
      return { state: 'superseded', detail: `Revision ${target} was already published by ${row.actor}` }
    },
    retryHint: 'preview again and publish with its exact phrase.',
  })
  return settled(outcome, `Bounty revision ${target}`)
}

/** The latest audit entry of the given kinds. Ordered here by recorded_at, so
 * a read-back never depends on the order Platform lists them in. */
function latest(view: Operator, kinds: string[], matches: (entry: Operator['audit'][number]) => boolean = () => true) {
  // An entry without a readable time cannot be ordered, so it is never latest.
  return [...view.audit]
    .filter((entry) => !Number.isNaN(Date.parse(entry.recorded_at)))
    .sort((a, b) => Date.parse(b.recorded_at) - Date.parse(a.recorded_at))
    .find((entry) => kinds.includes(entry.kind) && matches(entry))
}

/** The control in force: the latest entry of one family of controls within a
 * scope. Two recorded at the same instant leave no latest one ('tied'), so
 * neither can be read as a write's outcome. Controls carry no id, so the one in
 * force may be this write or an earlier identical one; an older matching entry
 * with a later control after it cannot show whether this write was either. */
function inForce(view: Operator, kinds: string[], within: (entry: Operator['audit'][number]) => boolean = () => true) {
  const control = latest(view, kinds, within)
  if (control && view.audit.some((entry) => entry !== control && kinds.includes(entry.kind) && within(entry) &&
    Date.parse(entry.recorded_at) === Date.parse(control.recorded_at))) return 'tied'
  return control
}

export async function setBountyClaimsPaused(actor: string, rawInput: unknown) {
  const input = bountyPauseInputSchema.parse(rawInput)
  const kind = input.paused ? 'claims_paused' : 'claims_resumed'
  const outcome = await platformAdminWrite(`${ADMIN}/${input.bountyId}/claims-paused`, {
    actor,
    operatorProof: true,
    body: { paused: input.paused, reason: input.reason, confirmation: input.confirmation },
  }, {
    parse: parsed(bountySummarySchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const control = inForce(view, ['claims_paused', 'claims_resumed'])
      if (control === 'tied') return { state: 'absent' }
      const own = latest(view, [kind], (entry) => entry.actor === actor.trim() && entry.reason === input.reason)
      if (control && control === own) {
        return { state: 'applied', value: bountySummarySchema.parse(view.detail.summary) }
      }
      // Later controls hide whether this write was one of them.
      if (own || !control || control.kind !== kind) return { state: 'absent' }
      // No record of this write, and the state is already what it asked for,
      // set by someone else, so Platform refuses it if it is still in flight.
      return { state: 'superseded', detail: `New claims were already ${input.paused ? 'paused' : 'resumed'} by ${control.actor}` }
    },
    retryHint: 'read the bounty and retry with the same input.',
  })
  return settled(outcome, 'The claims pause')
}

function submissionOf(claim: Claim, submissionId: string) {
  return claim.submissions.find((item) => item.submission_id === submissionId)
}

export async function reviewBountySubmission(actor: string, rawInput: unknown) {
  const input = bountyReviewInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/claims/${input.claimId}/review`, {
    actor,
    operatorProof: true,
    body: {
      claim_id: input.claimId,
      submission_id: input.submissionId,
      decision: input.decision,
      reason: input.reason,
      rework_days: input.reworkDays ?? null,
      attribution: input.attribution ?? null,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyClaimSchema),
    readBack: async () => {
      const claim = await fetchBountyClaim({ claimId: input.claimId })
      const submission = submissionOf(claim, input.submissionId)
      if (!submission?.decision) return { state: 'absent' }
      // The decision must be this one, by this operator: the public claim
      // names no reviewer, so the private audit confirms who decided.
      const decided = latest(await fetchBounty({ bountyId: claim.bounty_id }), ['review_decided'], (entry) =>
        entry.claim_id === input.claimId && entry.detail === `${input.decision} submission ${input.submissionId}`)
      const reworkMs = typeof submission.decided_at === 'string' && typeof submission.rework_deadline_at === 'string'
        ? Date.parse(submission.rework_deadline_at) - Date.parse(submission.decided_at)
        : null
      // The requested decision without its audit entry, or a requested rework
      // whose times are missing or do not parse, cannot be compared, so the
      // outcome stays unknown. Other decisions have no rework to compare.
      if (
        submission.decision === input.decision &&
        (!decided || Number.isNaN(reworkMs) || (input.reworkDays !== undefined && reworkMs === null))
      ) return { state: 'absent' }
      if (
        decided?.actor === actor.trim() && decided.reason === input.reason &&
        submission.decision === input.decision && submission.decision_reason === input.reason &&
        (submission.attribution ?? null) === (input.attribution ?? null) &&
        reworkMs === (input.reworkDays === undefined ? null : input.reworkDays * 86_400_000)
      ) {
        return { state: 'applied', value: claim }
      }
      return { state: 'superseded', detail: `Submission ${input.submissionId} was already decided: ${submission.decision}` }
    },
    retryHint: 'read the claim and retry with the same input.',
  })
  return settled(outcome, 'The review decision')
}

export async function reassignBountyReviewer(actor: string, rawInput: unknown) {
  const input = bountyReassignInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/${input.bountyId}/reviewer`, {
    actor,
    operatorProof: true,
    body: { reviewer_actor: input.reviewerActor, reason: input.reason, confirmation: input.confirmation },
  }, {
    parse: parsed(bountySummarySchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const reviewer = input.reviewerActor.trim()
      // A publication binds a reviewer too, so this assignment must be the
      // latest of either, and its reviewer the one Platform has in force.
      const control = inForce(view, ['reviewer_assigned', 'revision_published'])
      if (
        control !== 'tied' && control?.kind === 'reviewer_assigned' && view.reviewer_actor === reviewer &&
        control.actor === actor.trim() && control.reason === input.reason && control.detail === `reviewer ${reviewer}`
      ) {
        return { state: 'applied', value: bountySummarySchema.parse(view.detail.summary) }
      }
      return { state: 'absent' }
    },
    retryHint: 'read the bounty and retry with the same input.',
  })
  return settled(outcome, 'The reviewer reassignment')
}

export async function controlBountySlot(actor: string, rawInput: unknown) {
  const input = bountySlotInputSchema.parse(rawInput)
  if ((input.action === 'cancel') !== (input.kind !== undefined)) {
    throw new Error('kind is required to cancel a slot, and only then')
  }
  const kind = input.action === 'cancel' ? 'slot_cancelled' : 'slot_reopened'
  const outcome = await platformAdminWrite(`${ADMIN}/slots/${input.slotId}/${input.action}`, {
    actor,
    operatorProof: true,
    body: input.action === 'cancel'
      ? { kind: input.kind, reason: input.reason, confirmation: input.confirmation }
      : { reason: input.reason, confirmation: input.confirmation },
  }, {
    parse: parsed(bountySummarySchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const control = inForce(view, ['slot_cancelled', 'slot_reopened'], (entry) => entry.slot_id === input.slotId)
      // Platform records a cancel's kind at the end of its detail: "... (team)".
      if (
        control !== 'tied' && control?.kind === kind && control.actor === actor.trim() && control.reason === input.reason &&
        (input.kind === undefined || control.detail.endsWith(` (${input.kind})`))
      ) {
        return { state: 'applied', value: bountySummarySchema.parse(view.detail.summary) }
      }
      return { state: 'absent' }
    },
    retryHint: 'read the bounty and retry with the same input.',
  })
  return settled(outcome, `The slot ${input.action}`)
}

export async function decideBountyAppeal(actor: string, rawInput: unknown) {
  const input = bountyAppealDecisionInputSchema.parse(rawInput)
  // Platform's rule, checked before sending: only an upheld appeal restores.
  if (input.upheld !== (input.restoreDays !== undefined)) {
    throw new Error('restoreDays is required to uphold an appeal, and only then.')
  }
  const outcome = await platformAdminWrite(`${ADMIN}/appeals/${input.appealId}/decision`, {
    actor,
    operatorProof: true,
    body: { upheld: input.upheld, reason: input.reason, restore_days: input.restoreDays ?? null, confirmation: input.confirmation },
  }, {
    parse: parsed(bountyClaimSchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const appeal = view.appeals.find((item) => item.appeal_id === input.appealId)
      if (!appeal || appeal.upheld === null || appeal.decided_at === null) return { state: 'absent' }
      // An upheld appeal restores a deadline counted from its decision.
      const restores = input.restoreDays === undefined ? null : Date.parse(appeal.decided_at) + input.restoreDays * 86_400_000
      const restored = appeal.restored_deadline_at === null ? null : Date.parse(appeal.restored_deadline_at)
      // Times that do not parse cannot be compared, so the outcome stays unknown.
      if (Number.isNaN(restores) || Number.isNaN(restored)) return { state: 'absent' }
      if (
        appeal.upheld === input.upheld && appeal.decided_by === actor.trim() &&
        appeal.decision_reason === input.reason && restored === restores
      ) {
        const claim = view.claims.find((item) => item.claim_id === appeal.claim_id)
        if (claim) return { state: 'applied', value: claim }
      }
      return { state: 'superseded', detail: `Appeal ${input.appealId} was already decided by ${appeal.decided_by}` }
    },
    retryHint: 'read the bounty and retry with the same input.',
  })
  return settled(outcome, 'The appeal decision')
}

function awardOf(claim: Claim) {
  return claim.obligations.find((item) => item.kind === 'award')
}

export async function awardBountyClaim(actor: string, rawInput: unknown) {
  const input = bountyAwardInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/claims/${input.claimId}/award`, {
    actor,
    operatorProof: true,
    body: {
      ...(input.amountAlphaRao !== undefined ? { amount_alpha_rao: input.amountAlphaRao } : {}),
      ...(input.amountCredits !== undefined ? { amount_credits: input.amountCredits } : {}),
      attribution: input.attribution,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyClaimSchema),
    readBack: async () => {
      const claim = await fetchBountyClaim({ claimId: input.claimId })
      const award = awardOf(claim)
      if (!award) return { state: 'absent' }
      const amountMatches = input.amountCredits !== undefined
        ? award.asset === 'ditto_credits' && award.amount_credits === input.amountCredits
        : award.asset === 'alpha' && award.amount_alpha_rao === input.amountAlphaRao
      if (amountMatches && award.attribution === input.attribution) {
        // The award's reason and operator are private: confirm them in the audit.
        const recorded = latest(await fetchBounty({ bountyId: claim.bounty_id }), ['award_recorded'], (entry) =>
          entry.obligation_id === award.obligation_id)
        if (recorded?.actor === actor.trim() && recorded.reason === input.reason) return { state: 'applied', value: claim }
      }
      return { state: 'superseded', detail: `Claim ${input.claimId} already has an award` }
    },
    retryHint: 'read the claim and retry with the same input.',
  })
  return settled(outcome, 'The award')
}

export async function setBountyPayoutPolicy(actor: string, rawInput: unknown) {
  const input = bountyPayoutPolicyInputSchema.parse(rawInput)
  const target = input.expectedRevision + 1
  const outcome = await platformAdminWrite(`${ADMIN}/payout-policy`, {
    actor,
    operatorProof: true,
    body: {
      expected_revision: input.expectedRevision,
      single_approver_max_alpha_rao: input.singleApproverMaxAlphaRao,
      dual_approver_max_alpha_rao: input.dualApproverMaxAlphaRao,
      ...(input.singleApproverMaxCredits !== undefined
        ? { single_approver_max_credits: input.singleApproverMaxCredits }
        : {}),
      ...(input.dualApproverMaxCredits !== undefined
        ? { dual_approver_max_credits: input.dualApproverMaxCredits }
        : {}),
      reason: input.reason,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyPayoutPolicySchema),
    readBack: async () => {
      // Read this write's own revision, never the latest: a later revision
      // says nothing about whether this one committed.
      const policy = await fetchBountyPayoutPolicy({ revision: target })
      if (!policy) return { state: 'absent' }
      if (
        policy.single_approver_max_alpha_rao === input.singleApproverMaxAlphaRao &&
        policy.dual_approver_max_alpha_rao === input.dualApproverMaxAlphaRao &&
        (policy.single_approver_max_credits ?? null) === (input.singleApproverMaxCredits ?? null) &&
        (policy.dual_approver_max_credits ?? null) === (input.dualApproverMaxCredits ?? null) &&
        policy.actor === actor.trim() &&
        policy.reason === input.reason
      ) {
        return { state: 'applied', value: policy }
      }
      return { state: 'superseded', detail: `Payout policy revision ${target} was already written by ${policy.actor}` }
    },
    retryHint: 'read the payout policy and retry with its revision.',
  })
  return settled(outcome, `Payout policy revision ${target}`)
}

// The transfer state a rehearsal dispatch records for the outcome it asks.
const DISPATCHED_STATE = { confirmed: 'confirmed', failed: 'failed', unknown: 'uncertain' } as const

function obligationOf(claim: Claim, obligationId: string): Obligation | undefined {
  return claim.obligations.find((item) => item.obligation_id === obligationId)
}

export async function approveBountyObligation(actor: string, rawInput: unknown) {
  const input = bountyApprovalInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/obligations/${input.obligationId}/approve`, {
    actor,
    operatorProof: true,
    body: {
      round: input.round,
      payee_coldkey: input.payeeColdkey,
      ...(input.amountAlphaRao !== undefined ? { amount_alpha_rao: input.amountAlphaRao } : {}),
      ...(input.amountCredits !== undefined ? { amount_credits: input.amountCredits } : {}),
      policy_revision: input.policyRevision,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyObligationSchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const amountLabel = input.amountCredits !== undefined
        ? `${input.amountCredits} ditto credits`
        : `${input.amountAlphaRao} alpha rao`
      const detail = `round ${input.round} ${amountLabel} to ${input.payeeColdkey} under policy ${input.policyRevision}`
      const mine = latest(view, ['obligation_approved'], (entry) =>
        entry.obligation_id === input.obligationId && entry.actor === actor.trim() && entry.detail === detail)
      if (!mine) return { state: 'absent' }
      for (const claim of view.claims) {
        const owed = obligationOf(claim, input.obligationId)
        if (owed) return { state: 'applied', value: owed }
      }
      return { state: 'absent' }
    },
    retryHint: 'read the settlement queue and retry with the same input.',
  })
  return settled(outcome, 'The approval')
}

export async function dispatchBountyObligation(actor: string, rawInput: unknown) {
  const input = bountyDispatchInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/obligations/${input.obligationId}/dispatch`, {
    actor,
    operatorProof: true,
    body: {
      round: input.round,
      ...(input.rehearsalOutcome !== undefined ? { rehearsal_outcome: input.rehearsalOutcome } : {}),
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyObligationSchema),
    readBack: async () => {
      const claim = await fetchBountyClaim({ claimId: input.claimId })
      const owed = obligationOf(claim, input.obligationId)
      const transfer = owed?.transfers.find((item) => item.round === input.round)
      if (!owed || !transfer) return { state: 'absent' }
      // A round has one transfer, ever; it is this dispatch only if this
      // operator sent it, which the audit records.
      const view = await fetchBounty({ bountyId: claim.bounty_id })
      const dispatched = latest(view, ['transfer_dispatched'], (entry) =>
        entry.obligation_id === input.obligationId && entry.detail.startsWith(`round ${input.round} via `))
      // Without the audit entry, who dispatched it is unknown.
      if (!dispatched) return { state: 'absent' }
      if (dispatched.actor !== actor.trim()) {
        return { state: 'superseded', detail: `Round ${input.round} was already dispatched by ${dispatched.actor}` }
      }
      const reconciled = view.audit.some((entry) =>
        entry.kind === 'transfer_reconciled' && entry.detail.startsWith(`transfer ${transfer.transfer_id} `))
      if (reconciled) return { state: 'absent' }
      if (input.rehearsalOutcome !== undefined) {
        if (transfer.state === DISPATCHED_STATE[input.rehearsalOutcome]) {
          return { state: 'applied', value: owed }
        }
        return { state: 'absent' }
      }
      const liveStates = owed.asset === 'ditto_credits'
        ? ['confirmed', 'failed', 'expired', 'uncertain']
        : ['uncertain']
      if (liveStates.includes(transfer.state)) {
        return { state: 'applied', value: owed }
      }
      return { state: 'absent' }
    },
    retryHint: 'read the claim first: a recorded transfer must be reconciled, never sent again.',
  })
  return settled(outcome, 'The dispatch')
}

export async function reconcileBountyTransfer(actor: string, rawInput: unknown) {
  const input = bountyReconcileInputSchema.parse(rawInput)
  if (input.rehearsalOutcome !== undefined && (input.receipt !== undefined || input.manualOutcome !== undefined)) {
    throw new Error('rehearsalOutcome cannot be combined with receipt or manualOutcome')
  }
  if (input.receipt !== undefined && input.manualOutcome !== undefined) {
    throw new Error('provide either receipt or manualOutcome, not both')
  }
  if (input.manualOutcome !== undefined && (!input.reason?.trim() || input.reason.trim().length < 8)) {
    throw new Error('manualOutcome requires a non-blank reason of at least 8 characters')
  }
  const outcome = await platformAdminWrite(`${ADMIN}/transfers/${input.transferId}/reconcile`, {
    actor,
    operatorProof: true,
    body: {
      ...(input.rehearsalOutcome !== undefined ? { rehearsal_outcome: input.rehearsalOutcome } : {}),
      ...(input.receipt !== undefined ? { receipt: input.receipt } : {}),
      ...(input.manualOutcome !== undefined ? { manual_outcome: input.manualOutcome } : {}),
      ...(input.reason !== undefined ? { reason: input.reason } : {}),
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyObligationSchema),
    readBack: async () => {
      const claim = await fetchBountyClaim({ claimId: input.claimId })
      const owed = claim.obligations.find((item) => item.transfers.some((t) => t.transfer_id === input.transferId))
      const transfer = owed?.transfers.find((item) => item.transfer_id === input.transferId)
      if (!owed || !transfer) return { state: 'absent' }
      const asked = input.rehearsalOutcome ?? input.manualOutcome
      const own = latest(await fetchBounty({ bountyId: claim.bounty_id }), ['transfer_reconciled'], (entry) =>
        entry.actor === actor.trim() &&
        entry.detail.startsWith(`transfer ${input.transferId} `) &&
        (asked ? entry.detail.endsWith(` (asked ${asked})`) : !entry.detail.includes(' (asked ')) &&
        (input.reason === undefined || entry.reason === input.reason))
      const left = own?.detail.match(/: (\w+)(?: \(asked .+\))?$/)?.[1]
      if (own && left === transfer.state) return { state: 'applied', value: owed }
      // A later settlement hides whether this write was the entry found.
      if (own || ['dispatched', 'uncertain'].includes(transfer.state)) return { state: 'absent' }
      // No record of this write, and the transfer is settled, so Platform
      // refuses it if it is still in flight.
      return { state: 'superseded', detail: `Transfer ${input.transferId} was already reconciled (${transfer.state})` }
    },
    retryHint: 'retry with the same input.',
  })
  return settled(outcome, 'The reconciliation')
}

export async function recordBountyFact(actor: string, rawInput: unknown) {
  const input = bountyFactInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/claims/${input.claimId}/facts`, {
    actor,
    operatorProof: true,
    body: { kind: input.kind, reference: input.reference, confirmation: input.confirmation },
  }, {
    parse: parsed(bountyClaimSchema),
    readBack: async () => {
      const claim = await fetchBountyClaim({ claimId: input.claimId })
      if (claim.facts.some((item) => item.kind === input.kind && item.reference === input.reference)) {
        return { state: 'applied', value: claim }
      }
      if (!claim.facts.some((item) => item.kind === input.kind)) return { state: 'absent' }
      return { state: 'superseded', detail: `Claim ${input.claimId} already records a ${input.kind} fact` }
    },
    retryHint: 'retry with the same input.',
  })
  return settled(outcome, 'The delivery fact')
}

/** The record that superseded `expected` (0: the first record), if any.
 *
 * Each evaluation write names the record it supersedes, so this is the exact
 * record the write would create: once another write took that place, this
 * one can never apply.
 */
function successor<T>(history: T[], id: (record: T) => number, expected: number): T | undefined {
  const ordered = [...history].sort((a, b) => id(a) - id(b))
  if (expected === 0) return ordered[0]
  const at = ordered.findIndex((record) => id(record) === expected)
  return at === -1 ? undefined : ordered[at + 1]
}

export async function recordBountyEvaluationEntry(actor: string, rawInput: unknown) {
  const input = bountyEvaluationEntryInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/${input.bountyId}/evaluation/entries`, {
    actor,
    operatorProof: true,
    body: {
      kind: input.kind,
      metric: input.metric,
      value: input.value,
      expected_entry_id: input.expectedEntryId,
      note: input.note ?? null,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyEvaluationEntrySchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const history = (view.evaluation?.entries ?? [])
        .filter((entry) => entry.kind === input.kind && entry.metric === input.metric)
      const made = successor(history, (entry) => entry.entry_id, input.expectedEntryId)
      if (!made) return { state: 'absent' }
      if (
        made.value === input.value && made.note === (input.note ?? null) && made.reason === input.reason &&
        made.actor === actor.trim()
      ) {
        return { state: 'applied', value: made }
      }
      return { state: 'superseded', detail: `Entry ${made.entry_id} was already recorded by ${made.actor}` }
    },
    retryHint: 'read the bounty for its current entry and retry naming it.',
  })
  return settled(outcome, `The ${input.kind} of ${input.metric}`)
}

export async function recordBountyEvaluationDecision(actor: string, rawInput: unknown) {
  const input = bountyEvaluationDecisionInputSchema.parse(rawInput)
  const outcome = await platformAdminWrite(`${ADMIN}/${input.bountyId}/evaluation/decisions`, {
    actor,
    operatorProof: true,
    body: {
      decision: input.decision,
      integration_status: input.integrationStatus,
      expected_decision_id: input.expectedDecisionId,
      reasons: input.reasons,
      confirmation: input.confirmation,
    },
  }, {
    parse: parsed(bountyEvaluationDecisionSchema),
    readBack: async () => {
      const view = await fetchBounty({ bountyId: input.bountyId })
      const made = successor(view.evaluation?.decisions ?? [], (decided) => decided.decision_id, input.expectedDecisionId)
      if (!made) return { state: 'absent' }
      if (
        made.decision === input.decision && made.integration_status === input.integrationStatus &&
        made.reasons === input.reasons && made.actor === actor.trim()
      ) {
        return { state: 'applied', value: made }
      }
      return { state: 'superseded', detail: `Decision ${made.decision_id} was already recorded by ${made.actor}` }
    },
    retryHint: 'read the bounty for its current decision and retry naming it.',
  })
  return settled(outcome, 'The evaluation decision')
}
