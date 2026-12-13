import {
  listModelTrainingSubmissionsInputSchema,
  modelTrainingBoardSchema,
  modelTrainingRunDetailSchema,
  modelTrainingRunIdInputSchema,
  modelTrainingScorerStatusSchema,
  modelTrainingSeasonSchema,
  modelTrainingSettingsControlSchema,
  modelTrainingSettingsRevisionSchema,
  modelTrainingSubmissionDetailSchema,
  modelTrainingSubmissionIdInputSchema,
  modelTrainingSubmissionListSchema,
  rejectModelTrainingInputSchema,
  rescoreModelTrainingInputSchema,
  rotateModelTrainingSeasonInputSchema,
  setModelTrainingSettingsInputSchema,
} from '../lib/model-training.schemas'
import { PlatformAdminError, platformAdminRequest } from './ditto.server'

// model_training (Data + Methodology + Verified Weights) Backroom operator surface.
const BASE = '/api/v1/admin/model-training'

function refusal(cause: unknown, reread: string) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const recovery =
    cause.status === 422
      ? 'correct the refused fields and resubmit.'
      : `re-read ${reread} and resubmit with what it reports.`
  return new Error(`${cause.message}. Nothing was applied: ${recovery}`)
}

async function guarded<T>(reread: string, operation: () => Promise<T>): Promise<T> {
  try {
    return await operation()
  } catch (cause) {
    throw refusal(cause, reread) ?? cause
  }
}

export async function fetchModelTrainingSettings() {
  return modelTrainingSettingsControlSchema.parse(
    await platformAdminRequest(`${BASE}/settings`),
  )
}

export async function setModelTrainingSettings(rawInput: unknown, actor: string) {
  const input = setModelTrainingSettingsInputSchema.parse(rawInput)
  return guarded('get_model_training_settings', async () =>
    modelTrainingSettingsRevisionSchema.parse(
      await platformAdminRequest(`${BASE}/settings`, {
        method: 'POST',
        actor,
        body: {
          scope: '*',
          expected_revision: input.expectedRevision,
          settings: input.settings,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

export async function listModelTrainingSubmissions(rawInput: unknown) {
  const input = listModelTrainingSubmissionsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.hotkey) params.set('hotkey', input.hotkey)
  if (input.status) params.set('status', input.status)
  const page = modelTrainingSubmissionListSchema.parse(
    await platformAdminRequest(`${BASE}/submissions?${params}`),
  )
  const total = page.total ?? page.submissions.length
  return {
    ...page,
    total,
    limit: input.limit,
    offset: input.offset,
    returned: page.submissions.length,
    has_more: input.offset + page.submissions.length < total,
  }
}

export async function fetchModelTrainingSubmission(rawInput: unknown) {
  const { submissionId } = modelTrainingSubmissionIdInputSchema.parse(rawInput)
  return modelTrainingSubmissionDetailSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(submissionId)}`,
    ),
  )
}

export async function fetchModelTrainingRun(rawInput: unknown) {
  const { runId } = modelTrainingRunIdInputSchema.parse(rawInput)
  return modelTrainingRunDetailSchema.parse(
    await platformAdminRequest(`${BASE}/runs/${encodeURIComponent(runId)}`),
  )
}

export async function rescoreModelTrainingSubmission(rawInput: unknown, actor: string) {
  const input = rescoreModelTrainingInputSchema.parse(rawInput)
  return guarded('get_model_training_submission', async () =>
    modelTrainingSubmissionDetailSchema.parse(
      await platformAdminRequest(
        `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/rescore`,
        {
          method: 'POST',
          actor,
          body: {
            expected_status: input.expectedStatus,
            reason: input.reason,
            actor,
            confirmation: input.confirmation,
          },
        },
      ),
    ),
  )
}

export async function rejectModelTrainingSubmission(rawInput: unknown, actor: string) {
  const input = rejectModelTrainingInputSchema.parse(rawInput)
  return guarded('get_model_training_submission', async () =>
    modelTrainingSubmissionDetailSchema.parse(
      await platformAdminRequest(
        `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/reject`,
        {
          method: 'POST',
          actor,
          body: {
            expected_status: input.expectedStatus,
            reason: input.reason,
            actor,
            confirmation: input.confirmation,
          },
        },
      ),
    ),
  )
}

export async function fetchModelTrainingBoard() {
  return modelTrainingBoardSchema.parse(
    await platformAdminRequest('/api/v1/model-training/board'),
  )
}

export async function fetchModelTrainingScorer() {
  return modelTrainingScorerStatusSchema.parse(
    await platformAdminRequest(`${BASE}/scorer`),
  )
}

export async function rotateModelTrainingSeason(rawInput: unknown, actor: string) {
  const input = rotateModelTrainingSeasonInputSchema.parse(rawInput)
  return guarded('get_model_training_scorer', async () =>
    modelTrainingSeasonSchema.parse(
      await platformAdminRequest(`${BASE}/seasons/rotate`, {
        method: 'POST',
        actor,
        body: {
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
          promote_leader_to_king: input.promoteLeaderToKing,
        },
      }),
    ),
  )
}
