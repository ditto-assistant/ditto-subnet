import {
  duelingSeasonSchema,
  duelingSeasonsSchema,
  duelingSlicesSchema,
  generatorSourceReleasesSchema,
  getDuelingSeasonInputSchema,
  getDuelingSliceArchiveInputSchema,
  listDuelingSlicesInputSchema,
  listGeneratorSourceReleasesInputSchema,
  republishDuelingCommitmentInputSchema,
  restoreDuelingSliceInputSchema,
  retryDuelingSliceInputSchema,
  rotateDuelingSeasonInputSchema,
  setDuelingSliceArchiveInputSchema,
  sliceArchiveRevisionSchema,
  sliceArchiveStatusSchema,
  sliceRestoreSchema,
} from '../lib/dueling.schemas'
import { PlatformAdminError, platformAdminRequest } from './ditto.server'

const BASE = '/api/v1/admin/generator-competition/dueling'

// Without a season id: the dueling target plus the open (current), committed
// (next) and recent seasons. With one: that season in full.
export async function fetchDuelingSeason(rawInput: unknown) {
  const { seasonId } = getDuelingSeasonInputSchema.parse(rawInput)
  if (seasonId) {
    return duelingSeasonSchema.parse(
      await platformAdminRequest(`${BASE}/seasons/${encodeURIComponent(seasonId)}`),
    )
  }
  return duelingSeasonsSchema.parse(await platformAdminRequest(`${BASE}/seasons`))
}

export async function listDuelingSlices(rawInput: unknown) {
  const input = listDuelingSlicesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.seasonId) params.set('season_id', input.seasonId)
  if (input.preparationId) params.set('preparation_id', input.preparationId)
  if (input.status) params.set('status', input.status)
  return duelingSlicesSchema.parse(await platformAdminRequest(`${BASE}/slices?${params}`))
}

// Every pinned generator's source release: due time, status and the policy
// snapshot it was computed under.
export async function listGeneratorSourceReleases(rawInput: unknown) {
  const input = listGeneratorSourceReleasesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.status) params.set('status', input.status)
  if (input.submissionId) params.set('submission_id', input.submissionId)
  return generatorSourceReleasesSchema.parse(
    await platformAdminRequest(`${BASE}/source-releases?${params}`),
  )
}

export async function rotateDuelingSeason(rawInput: unknown, actor: string) {
  const input = rotateDuelingSeasonInputSchema.parse(rawInput)
  try {
    return duelingSeasonSchema.parse(
      await platformAdminRequest(`${BASE}/rotate`, {
        method: 'POST',
        actor,
        body: {
          ...(input.seasonId ? { season_id: input.seasonId } : {}),
          immediate: input.immediate,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    )
  } catch (cause) {
    if (cause instanceof PlatformAdminError && cause.status === 409) {
      throw new Error(
        `Nothing was rotated: ${cause.message}. Re-read get_dueling_season and retry only `
        + 'against an open season that has not already been rotated.',
      )
    }
    throw cause
  }
}

// Re-elect validators to publish a committed season's dds1 commitment
// (audited); returns the season in full.
export async function republishDuelingSeasonCommitment(rawInput: unknown, actor: string) {
  const input = republishDuelingCommitmentInputSchema.parse(rawInput)
  try {
    return duelingSeasonSchema.parse(
      await platformAdminRequest(
        `${BASE}/seasons/${encodeURIComponent(input.seasonId)}/republish-commitment`,
        {
          method: 'POST',
          actor,
          body: { reason: input.reason, actor, confirmation: input.confirmation },
        },
      ),
    )
  } catch (cause) {
    if (cause instanceof PlatformAdminError && cause.status === 409) {
      throw new Error(
        `Nothing was republished: ${cause.message}. Re-read get_dueling_season (seasonId); `
        + 'republish only a committed season whose publication has not reached its target.',
      )
    }
    throw cause
  }
}

// Re-queue exactly one failed slice preparation (audited); returns its row.
export async function retryDuelingSlicePreparation(rawInput: unknown, actor: string) {
  const input = retryDuelingSliceInputSchema.parse(rawInput)
  try {
    return duelingSlicesSchema.shape.slices.element.parse(
      await platformAdminRequest(
        `${BASE}/slices/${encodeURIComponent(input.preparationId)}/retry`,
        {
          method: 'POST',
          actor,
          body: {
            expected_status: input.expectedStatus,
            expected_error: input.expectedError,
            reason: input.reason,
            actor,
            confirmation: input.confirmation,
            force: input.force,
          },
        },
      ),
    )
  } catch (cause) {
    if (cause instanceof PlatformAdminError && cause.status === 409) {
      throw new Error(
        `Nothing was retried: ${cause.message}. Re-read list_dueling_slices `
        + '(preparationId); retry only while the row is retryable and its status and '
        + 'error match, otherwise follow its retry_refusal (for example rotate_dueling_season).',
      )
    }
    throw cause
  }
}

// Slice bytes in Postgres and in the private archive, plus the database disk.
export async function fetchDuelingSliceArchive(rawInput: unknown) {
  const { verifyPreparationId } = getDuelingSliceArchiveInputSchema.parse(rawInput)
  const query = verifyPreparationId
    ? `?verify_preparation_id=${encodeURIComponent(verifyPreparationId)}`
    : ''
  return sliceArchiveStatusSchema.parse(
    await platformAdminRequest(`${BASE}/slice-archive${query}`, { timeoutMs: 60_000 }),
  )
}

export async function setDuelingSliceArchive(rawInput: unknown, actor: string) {
  const input = setDuelingSliceArchiveInputSchema.parse(rawInput)
  return sliceArchiveRevisionSchema.parse(
    await platformAdminRequest(`${BASE}/slice-archive/settings`, {
      method: 'POST',
      actor,
      body: {
        expected_revision: input.expectedRevision,
        settings: { mode: input.mode, max_slices_per_tick: input.maxSlicesPerTick },
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    }),
  )
}

export async function restoreDuelingSlice(rawInput: unknown, actor: string) {
  const input = restoreDuelingSliceInputSchema.parse(rawInput)
  return sliceRestoreSchema.parse(
    await platformAdminRequest(
      `${BASE}/slice-archive/${encodeURIComponent(input.preparationId)}/restore`,
      {
        method: 'POST',
        actor,
        body: { reason: input.reason, actor, confirmation: input.confirmation },
      },
    ),
  )
}
