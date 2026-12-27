import {
  checkContributionInputSchema,
  closeContributionTaskInputSchema,
  contributionPageSchema,
  contributionPreviewSchema,
  contributionSchema,
  contributionTaskPageSchema,
  contributionTaskSchema,
  decideContributionInputSchema,
  listContributionTasksInputSchema,
  listContributionsInputSchema,
  mintContributionInputSchema,
  publishContributionTaskInputSchema,
  registerContributionInputSchema,
} from '../lib/popi-contributions.schemas'
import { platformAdminRequest } from './ditto.server'

const ADMIN = '/api/v1/admin/popi/contributions'
// A check reads GitHub about twenty times and the chain twice.
const CHECK_TIMEOUT_MS = 120_000

/** Writes carry the operator proof, so Platform records the signed-in person. */
function send(path: string, actor: string, body?: unknown, timeoutMs?: number) {
  return platformAdminRequest(path, {
    method: 'POST',
    actor,
    operatorProof: true,
    ...(body !== undefined ? { body } : {}),
    ...(timeoutMs !== undefined ? { timeoutMs } : {}),
  })
}

export async function fetchContributionPreview() {
  return contributionPreviewSchema.parse(await platformAdminRequest(`${ADMIN}/preview`))
}

export async function listContributions(rawInput: unknown = {}) {
  const { limit, offset } = listContributionsInputSchema.parse(rawInput)
  return contributionPageSchema.parse(
    await platformAdminRequest(`${ADMIN}?limit=${limit}&offset=${offset}`),
  )
}

export async function listContributionTasks(rawInput: unknown = {}) {
  const { limit, offset } = listContributionTasksInputSchema.parse(rawInput)
  return contributionTaskPageSchema.parse(
    await platformAdminRequest(`${ADMIN}/tasks?limit=${limit}&offset=${offset}`),
  )
}

export async function publishContributionTask(rawInput: unknown, actor: string) {
  const input = publishContributionTaskInputSchema.parse(rawInput)
  return contributionTaskSchema.parse(
    await send(`${ADMIN}/tasks`, actor, {
      repo: input.repo,
      issue_number: input.issueNumber,
      slug: input.slug,
      title: input.title,
      scope: input.scope,
      acceptance_evidence: input.acceptanceEvidence,
      max_tier: input.maxTier,
      reason: input.reason,
      confirmation: input.confirmation,
    }),
  )
}

export async function closeContributionTask(rawInput: unknown, actor: string) {
  const input = closeContributionTaskInputSchema.parse(rawInput)
  return contributionTaskSchema.parse(
    await send(`${ADMIN}/tasks/${input.taskId}/close`, actor, { reason: input.reason }),
  )
}

export async function registerContribution(rawInput: unknown, actor: string) {
  const input = registerContributionInputSchema.parse(rawInput)
  return contributionSchema.parse(
    await send(ADMIN, actor, { task_id: input.taskId, pr_number: input.prNumber }),
  )
}

export async function checkContribution(rawInput: unknown, actor: string) {
  const input = checkContributionInputSchema.parse(rawInput)
  return contributionSchema.parse(
    await send(`${ADMIN}/${input.contributionId}/check`, actor, undefined, CHECK_TIMEOUT_MS),
  )
}

export async function decideContribution(rawInput: unknown, actor: string) {
  const input = decideContributionInputSchema.parse(rawInput)
  return contributionSchema.parse(
    await send(`${ADMIN}/${input.contributionId}/decisions`, actor, {
      check_id: input.checkId,
      kind: input.kind,
      ...(input.tier !== undefined ? { tier: input.tier } : {}),
      reason: input.reason,
      ...(input.councilVotes !== undefined ? { council_votes: input.councilVotes } : {}),
    }),
  )
}

export async function mintContribution(rawInput: unknown, actor: string) {
  const input = mintContributionInputSchema.parse(rawInput)
  return contributionSchema.parse(
    await send(
      `${ADMIN}/${input.contributionId}/mint`,
      actor,
      { tier: input.tier, confirmation: input.confirmation },
      CHECK_TIMEOUT_MS,
    ),
  )
}
