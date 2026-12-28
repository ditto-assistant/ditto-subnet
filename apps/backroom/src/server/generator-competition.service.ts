import { ARCHIVE_CHUNK_TIMEOUT_MS, archiveChunkSchema } from '../lib/admin.schemas'
import {
  closeGeneratorRoundInputSchema,
  defaultGeneratorResponseSchema,
  generatorRoundDatasetChunkSchema,
  generatorRoundDatasetInputSchema,
  generatorRoundDetailSchema,
  generatorRoundIndexInputSchema,
  generatorRoundListSchema,
  generatorRoundLoopSchema,
  generatorRoundPreviewSchema,
  generatorRoundTickSchema,
  generatorScorerStatusSchema,
  listGeneratorRoundsInputSchema,
  generatorPrescreenListSchema,
  generatorSinglePassDetailSchema,
  generatorSinglePassInputSchema,
  generatorSinglePassStatusSchema,
  listGeneratorPrescreensInputSchema,
  registerDefaultGeneratorInputSchema,
  defaultGeneratorUploadResponseSchema,
  tickGeneratorRoundsInputSchema,
  releaseRoundLeaseInputSchema,
  republishRoundCommitmentInputSchema,
  voidGeneratorRoundInputSchema,
  generatorBoardSchema,
  generatorProbeSchema,
  generatorPromotionCandidatesSchema,
  generatorRunDetailSchema,
  generatorRunIdInputSchema,
  generatorSettingsControlSchema,
  generatorSettingsRevisionSchema,
  generatorSourceArchiveInputSchema,
  generatorSourceExcerptInputSchema,
  generatorSourceExcerptSchema,
  generatorSourceListingSchema,
  generatorSourceSearchInputSchema,
  generatorSourceSearchResultSchema,
  generatorSubmissionDetailSchema,
  generatorSubmissionIdInputSchema,
  generatorSubmissionListSchema,
  generatorUnreleasedCopySignalInputSchema,
  generatorUnreleasedCopySignalListSchema,
  generatorUnreleasedCopySignalSchema,
  generatorUnreleasedCopySignalsInputSchema,
  generatorPromotionInputSchema,
  listGeneratorSubmissionsInputSchema,
  clearGeneratorHoldInputSchema,
  holdGeneratorInputSchema,
  rejectGeneratorInputSchema,
  reinstateGeneratorInputSchema,
  rescoreGeneratorInputSchema,
  rotateGeneratorProbeInputSchema,
  setGeneratorSettingsInputSchema,
  generatorFrontierAffectedReportSchema,
  generatorFrontierAuditDetailSchema,
  generatorFrontierAuditInputSchema,
  generatorFrontierAuditListSchema,
  generatorFrontierSchema,
  listGeneratorFrontierAffectedInputSchema,
  listGeneratorFrontierAuditsInputSchema,
  reselectGeneratorFrontierAffectedInputSchema,
  rerunGeneratorFrontierInputSchema,
  ruleGeneratorFrontierAuditInputSchema,
  ruleGeneratorOracleInputSchema,
  settleGeneratorFrontierInputSchema,
  GENERATOR_SETTINGS_SCOPE,
} from '../lib/generator-competition.schemas'
import { PlatformAdminError, platformAdminRequest } from './ditto.server'

// Shadow generator competition operator surface. Reads are plain admin GETs
// over Platform's /admin/generator-competition endpoints plus the public
// board. Generator source crosses this boundary only through the source
// reads below (artifact scope; Platform audits each one under the operator's
// actor), a run's seeds appear only after it finished, probe seeds are never
// served at all, and a round's secret only after its privacy window.

const BASE = '/api/v1/admin/generator-competition'

export async function fetchGeneratorSettings() {
  return generatorSettingsControlSchema.parse(await platformAdminRequest(`${BASE}/settings`))
}

// Keep Platform's refusal text verbatim and append the recovery for that
// refusal: only a stale or concurrent write is fixed by re-reading.
function settingsRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const recovery = /override_dueling_stop/.test(cause.message)
    ? 'Nothing was applied. To close uploads, resubmit with uploads_paused=true and mode and dueling_enabled unchanged. Only to stop agent scoring on purpose, resubmit with overrideDuelingStop=true.'
    : /confirmation/i.test(cause.message)
    ? 'Nothing was applied: the confirmation must be "APPLY GENERATOR COMPETITION <MODE>" naming the mode this revision applies.'
    : /generator scorer/i.test(cause.message)
      ? 'Nothing was applied: the live generator scorer (get_generator_scorer) refuses that cases_per_seed. Redeploy the scorer first, or resubmit with overrideScorerCapability=true to apply it anyway (rounds void with an infra reason and qualifications wait until a capable scorer polls).'
      : cause.status === 422
      ? 'Nothing was applied: correct the refused settings (min_solver_owners <= min_panel <= panel_size, every field inside its bound) and resubmit with the same expectedRevision.'
      : 'Nothing was applied: re-read get_generator_competition_settings and resubmit with the revision it reports.'
  return new Error(`${cause.message}. ${recovery}`)
}

// Reads default a field an older Platform omits. A write must not use that
// default to report a setting Platform silently dropped: an older Platform
// ignores unknown fields and stores the revision without them. A dropped field
// whose requested value equals that default changed nothing and is fine.
function droppedSettings(
  raw: unknown,
  requested: Record<string, unknown>,
  stored: Record<string, unknown>,
) {
  const returned = (raw as { settings?: unknown } | null)?.settings
  const returnedFields = returned !== null && typeof returned === 'object' ? returned : {}
  return Object.keys(requested).filter(
    (field) => !(field in returnedFields) && requested[field] !== stored[field],
  )
}

export async function setGeneratorSettings(rawInput: unknown, actor: string) {
  const input = setGeneratorSettingsInputSchema.parse(rawInput)
  let raw: unknown
  try {
    // The POST's own response is the revision this write created; a re-read
    // could report a concurrent write as if it were this one.
    raw = await platformAdminRequest(`${BASE}/settings`, {
      method: 'POST',
      actor,
      body: {
        scope: GENERATOR_SETTINGS_SCOPE,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
        ...(input.overrideScorerCapability ? { override_scorer_capability: true } : {}),
        ...(input.overrideDuelingStop ? { override_dueling_stop: true } : {}),
      },
    })
  } catch (cause) {
    throw settingsRefusal(cause) ?? cause
  }
  const created = generatorSettingsRevisionSchema.parse(raw)
  const dropped = droppedSettings(raw, input.settings, created.settings)
  if (dropped.length > 0) {
    throw new Error(
      `Platform stored revision ${created.revision} without ${dropped.join(', ')}: it predates `
      + 'that setting, so the stored revision uses the default rather than the value you sent '
      + '(for upload_fee_required, generator uploads stay free). Deploy the Platform release '
      + 'that supports it, then re-read get_generator_competition_settings and write again.',
    )
  }
  return created
}

export async function listGeneratorSubmissions(rawInput: unknown) {
  const input = listGeneratorSubmissionsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.hotkey) params.set('hotkey', input.hotkey)
  if (input.status) params.set('status', input.status)
  return generatorSubmissionListSchema.parse(
    await platformAdminRequest(`${BASE}/submissions?${params}`),
  )
}

export async function fetchGeneratorSubmission(rawInput: unknown) {
  const { submissionId } = generatorSubmissionIdInputSchema.parse(rawInput)
  return generatorSubmissionDetailSchema.parse(
    await platformAdminRequest(`${BASE}/submissions/${encodeURIComponent(submissionId)}`),
  )
}

export async function fetchGeneratorUnreleasedCopySignals(rawInput: unknown) {
  const input = generatorUnreleasedCopySignalsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    flagged_only: String(input.flaggedOnly),
    min_score: String(input.minScore),
    limit: String(input.limit),
    offset: String(input.offset),
  })
  return generatorUnreleasedCopySignalListSchema.parse(
    await platformAdminRequest(`${BASE}/unreleased-copy/signals?${params}`),
  )
}

export async function fetchGeneratorUnreleasedCopySignal(rawInput: unknown) {
  const input = generatorUnreleasedCopySignalInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  if (input.live) params.set('live', 'true')
  const suffix = params.size > 0 ? `?${params}` : ''
  return generatorUnreleasedCopySignalSchema.parse(
    await platformAdminRequest(
      `${BASE}/unreleased-copy/submissions/${encodeURIComponent(input.submissionId)}${suffix}`,
    ),
  )
}

export async function fetchGeneratorRun(rawInput: unknown) {
  const { runId } = generatorRunIdInputSchema.parse(rawInput)
  return generatorRunDetailSchema.parse(
    await platformAdminRequest(`${BASE}/runs/${encodeURIComponent(runId)}`),
  )
}

export async function fetchGeneratorSourceFiles(rawInput: unknown, actor: string) {
  const { submissionId } = generatorSubmissionIdInputSchema.parse(rawInput)
  return generatorSourceListingSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(submissionId)}/source-files`,
      { actor },
    ),
  )
}

// The exact stored archive (any status, any version), as one digest-verified
// base64 chunk. Platform audits every chunk under the operator actor.
export async function downloadGeneratorSourceArchive(rawInput: unknown, actor: string) {
  const input = generatorSourceArchiveInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    offset: String(input.offset),
    max_bytes: String(input.maxBytes),
  })
  return archiveChunkSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/source-archive?${query}`,
      { actor, timeoutMs: ARCHIVE_CHUNK_TIMEOUT_MS },
    ),
  )
}

export async function fetchGeneratorSourceExcerpt(rawInput: unknown, actor: string) {
  const input = generatorSourceExcerptInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    path: input.path,
    start_line: String(input.startLine),
    end_line: String(input.endLine),
  })
  return generatorSourceExcerptSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/source-file?${query}`,
      { actor },
    ),
  )
}

// Paging is server-side, as for screening source: Platform scans the whole
// archive, orders matches by (path, line) and returns the requested window.
export async function searchGeneratorSource(
  rawInput: unknown,
  actor: string,
  limit: number,
  offset: number,
) {
  const input = generatorSourceSearchInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    pattern: input.pattern,
    mode: input.mode,
    ignore_case: String(input.ignoreCase),
    context: String(input.context),
    limit: String(limit),
    offset: String(offset),
  })
  if (input.pathGlob) query.set('path_glob', input.pathGlob)
  return generatorSourceSearchResultSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/source-search?${query}`,
      { actor },
    ),
  )
}

export async function fetchGeneratorProbe() {
  return generatorProbeSchema.parse(await platformAdminRequest(`${BASE}/probe`))
}

export async function fetchGeneratorPromotionCandidates(rawInput: unknown) {
  const { limit, offset } = generatorPromotionInputSchema.parse(rawInput)
  return generatorPromotionCandidatesSchema.parse(
    await platformAdminRequest(`${BASE}/promotion-candidates?limit=${limit}&offset=${offset}`),
  )
}

export async function fetchGeneratorBoard() {
  return generatorBoardSchema.parse(await platformAdminRequest('/api/v1/generator/board'))
}

export async function rotateGeneratorProbe(rawInput: unknown, actor: string) {
  const input = rotateGeneratorProbeInputSchema.parse(rawInput)
  return generatorProbeSchema.parse(
    await platformAdminRequest(`${BASE}/probe/rotate`, {
      method: 'POST',
      actor,
      body: { reason: input.reason, actor, confirmation: input.confirmation },
    }),
  )
}

export async function rescoreGenerator(rawInput: unknown, actor: string) {
  const input = rescoreGeneratorInputSchema.parse(rawInput)
  return generatorSubmissionDetailSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/rescore`,
      {
        method: 'POST',
        actor,
        body: { expected_status: 'active', reason: input.reason, actor },
      },
    ),
  )
}

/** Hold an active generator for operator review, or end any hold on it. */
async function changeGeneratorHold(
  path: 'review-hold' | 'clear-copy-hold',
  input: { submissionId: string, reason: string, confirmation: string },
  actor: string,
) {
  return generatorSubmissionDetailSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/${path}`,
      {
        method: 'POST',
        actor,
        body: {
          expected_status: 'active',
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      },
    ),
  )
}

export async function holdGenerator(rawInput: unknown, actor: string) {
  return changeGeneratorHold('review-hold', holdGeneratorInputSchema.parse(rawInput), actor)
}

export async function clearGeneratorHold(rawInput: unknown, actor: string) {
  return changeGeneratorHold('clear-copy-hold', clearGeneratorHoldInputSchema.parse(rawInput), actor)
}

export async function rejectGenerator(rawInput: unknown, actor: string) {
  const input = rejectGeneratorInputSchema.parse(rawInput)
  return generatorSubmissionDetailSchema.parse(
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
  )
}

export async function reinstateGenerator(rawInput: unknown, actor: string) {
  const input = reinstateGeneratorInputSchema.parse(rawInput)
  return generatorSubmissionDetailSchema.parse(
    await platformAdminRequest(
      `${BASE}/submissions/${encodeURIComponent(input.submissionId)}/reinstate`,
      {
        method: 'POST',
        actor,
        body: {
          expected_status: input.expectedStatus,
          expected_status_reason: input.expectedStatusReason,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
          override_operator_ruling: input.overrideOperatorRuling,
        },
      },
    ),
  )
}

// --- rounds ----------------------------------------------------------------

function roundRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  return new Error(
    `${cause.message}. Nothing was applied: re-read get_generator_round and retry with its current status.`,
  )
}

async function roundWrite<T>(operation: () => Promise<T>): Promise<T> {
  try {
    return await operation()
  } catch (cause) {
    throw roundRefusal(cause) ?? cause
  }
}

// A registration refusal is about the source or the confirmation, not a round,
// so its recovery never points at get_generator_round.
async function defaultGeneratorWrite<T>(operation: () => Promise<T>): Promise<T> {
  try {
    return await operation()
  } catch (cause) {
    if (cause instanceof PlatformAdminError && (cause.status === 409 || cause.status === 422)) {
      throw new Error(
        `${cause.message}. Nothing was registered: send the confirmation "REGISTER DEFAULT GENERATOR" with a source archive (an uploadKey from this operator's create_default_generator_upload, or sourceBase64) whose SHA-256 matches sourceSha256 and that no earlier upload already holds.`,
      )
    }
    throw cause
  }
}

export async function listGeneratorRounds(rawInput: unknown) {
  const { limit, offset } = listGeneratorRoundsInputSchema.parse(rawInput)
  return generatorRoundListSchema.parse(
    await platformAdminRequest(`${BASE}/rounds?limit=${limit}&offset=${offset}`),
  )
}

export async function listGeneratorPrescreens(rawInput: unknown) {
  const { limit, offset } = listGeneratorPrescreensInputSchema.parse(rawInput)
  return generatorPrescreenListSchema.parse(
    await platformAdminRequest(`${BASE}/prescreens?limit=${limit}&offset=${offset}`),
  )
}

export async function fetchGeneratorSinglePass(rawInput: unknown) {
  const { batchIndex, limit, offset } = generatorSinglePassInputSchema.parse(rawInput)
  if (batchIndex !== undefined) {
    return generatorSinglePassDetailSchema.parse(
      await platformAdminRequest(`${BASE}/single-pass/${batchIndex}`),
    )
  }
  return generatorSinglePassStatusSchema.parse(
    await platformAdminRequest(`${BASE}/single-pass?limit=${limit}&offset=${offset}`),
  )
}

export async function fetchGeneratorRound(rawInput: unknown) {
  const { roundIndex } = generatorRoundIndexInputSchema.parse(rawInput)
  return generatorRoundDetailSchema.parse(await platformAdminRequest(`${BASE}/rounds/${roundIndex}`))
}

export async function fetchGeneratorRoundPreview() {
  return generatorRoundPreviewSchema.parse(await platformAdminRequest(`${BASE}/rounds/preview`))
}

export async function fetchGeneratorScorer() {
  return generatorScorerStatusSchema.parse(await platformAdminRequest(`${BASE}/scorer`))
}

export async function fetchGeneratorRoundLoop() {
  return generatorRoundLoopSchema.parse(await platformAdminRequest(`${BASE}/rounds/loop`))
}

export async function tickGeneratorRounds(rawInput: unknown, actor: string) {
  tickGeneratorRoundsInputSchema.parse(rawInput)
  return generatorRoundTickSchema.parse(
    await platformAdminRequest(`${BASE}/rounds/tick`, { method: 'POST', actor, body: {} }),
  )
}

export async function fetchGeneratorRoundDataset(rawInput: unknown) {
  const { roundIndex, offset, limit } = generatorRoundDatasetInputSchema.parse(rawInput)
  // A bounded idempotent read: one retry absorbs a slow Platform moment.
  return generatorRoundDatasetChunkSchema.parse(
    await platformAdminRequest(
      `${BASE}/rounds/${roundIndex}/dataset/chunk?offset=${offset}&limit=${limit}`,
      { retries: 1 },
    ),
  )
}

export async function voidGeneratorRound(rawInput: unknown, actor: string) {
  const input = voidGeneratorRoundInputSchema.parse(rawInput)
  return roundWrite(async () =>
    generatorRoundDetailSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/void`, {
        method: 'POST',
        actor,
        body: {
          expected_status: input.expectedStatus,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

export async function closeGeneratorRound(rawInput: unknown, actor: string) {
  const input = closeGeneratorRoundInputSchema.parse(rawInput)
  return roundWrite(async () =>
    generatorRoundDetailSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/close`, {
        method: 'POST',
        actor,
        body: {
          expected_status: 'running',
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

export async function republishGeneratorRoundCommitment(rawInput: unknown, actor: string) {
  const input = republishRoundCommitmentInputSchema.parse(rawInput)
  return roundWrite(async () =>
    generatorRoundDetailSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/republish-commitment`, {
        method: 'POST',
        actor,
        body: {
          expected_status: 'committed',
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

export async function releaseGeneratorRoundLease(rawInput: unknown, actor: string) {
  const input = releaseRoundLeaseInputSchema.parse(rawInput)
  return roundWrite(async () =>
    generatorRoundDetailSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/release-lease`, {
        method: 'POST',
        actor,
        body: {
          agent_id: input.agentId,
          validator_hotkey: input.validatorHotkey,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

export async function createDefaultGeneratorUpload(actor: string) {
  return defaultGeneratorUploadResponseSchema.parse(
    await platformAdminRequest(`${BASE}/default-generator/upload-url`, {
      method: 'POST',
      actor,
      body: {},
    }),
  )
}

export async function registerDefaultGenerator(rawInput: unknown, actor: string) {
  const input = registerDefaultGeneratorInputSchema.parse(rawInput)
  if ((input.sourceBase64 === undefined) === (input.uploadKey === undefined)) {
    throw new Error(
      'Provide exactly one of uploadKey (from create_default_generator_upload) or sourceBase64. Nothing was registered.',
    )
  }
  return defaultGeneratorWrite(async () =>
    defaultGeneratorResponseSchema.parse(
      await platformAdminRequest(`${BASE}/default-generator`, {
        method: 'POST',
        actor,
        body: {
          miner_hotkey: input.minerHotkey,
          source_sha256: input.sourceSha256,
          source_base64: input.sourceBase64 ?? null,
          upload_key: input.uploadKey ?? null,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      }),
    ),
  )
}

// --- frontier cases ----------------------------------------------------------

type FrontierWriteKind = 'rule' | 'settle' | 'rerun' | 'reselect' | 'oracle'

// Keep Platform's refusal text and name what was not applied. A 409 is a
// state conflict (already ruled or settled, no open audit, a case outside the
// sample, a wrong confirmation): re-read the lane. A 422 is the request
// itself (a short reason, malformed case ids): correct it; re-reading fixes
// nothing.
export function frontierRefusal(kind: FrontierWriteKind, cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const nothing =
    kind === 'rule'
      ? 'Nothing was ruled'
      : kind === 'rerun'
        ? 'Nothing was re-run'
        : kind === 'reselect'
          ? 'Nothing was re-selected'
          : kind === 'oracle'
            ? 'No oracle ruling was recorded'
            : 'Nothing was settled'
  const recovery =
    cause.status === 422
      ? kind === 'rule'
        ? 'correct the refused fields (a reason of at least 8 characters, invalidCaseIds a list of round case ids) and resubmit.'
        : 'correct the refused fields (a reason of at least 8 characters) and resubmit.'
      : kind === 'rule'
        ? 're-read get_generator_round_frontier and get_generator_frontier_audit: the audit may already be ruled or the round settled, and an invalid ruling may name only cases from the sample; resubmit with the exact confirmation they imply.'
        : kind === 'rerun'
          ? 're-read get_generator_round_frontier: only held or zero-credit settled rounds with no live oracle lease can be re-run.'
          : kind === 'reselect'
            ? 're-read preview_generator_frontier_affected_datasets: check blockers (mode, frontier_enabled, challenger_columns) and pass the exact confirmation phrase with dryRun=false.'
            : kind === 'oracle'
              ? 're-read get_generator_single_pass: accept needs answers from the current oracle, and rerun needs any answers and no open oracle run.'
              : 're-read get_generator_round_frontier: the round may already be settled or have no frontier lane.'
  return new Error(`${cause.message}. ${nothing}: ${recovery}`)
}

async function frontierWrite<T>(
  kind: FrontierWriteKind,
  operation: () => Promise<T>,
): Promise<T> {
  try {
    return await operation()
  } catch (cause) {
    throw frontierRefusal(kind, cause) ?? cause
  }
}

export async function listGeneratorFrontierAudits(rawInput: unknown) {
  const { includeRuled, limit, offset } = listGeneratorFrontierAuditsInputSchema.parse(rawInput)
  return generatorFrontierAuditListSchema.parse(
    await platformAdminRequest(
      `${BASE}/frontier/audits?include_ruled=${includeRuled}&limit=${limit}&offset=${offset}`,
    ),
  )
}

export async function fetchGeneratorRoundFrontier(rawInput: unknown) {
  const { roundIndex } = generatorRoundIndexInputSchema.parse(rawInput)
  return generatorFrontierSchema.parse(
    await platformAdminRequest(`${BASE}/rounds/${roundIndex}/frontier`),
  )
}

export async function fetchGeneratorFrontierAudit(rawInput: unknown) {
  const { roundIndex, columnId, q } = generatorFrontierAuditInputSchema.parse(rawInput)
  const query = q ? `?q=${encodeURIComponent(q)}` : ''
  return generatorFrontierAuditDetailSchema.parse(
    await platformAdminRequest(
      `${BASE}/rounds/${roundIndex}/frontier/audits/${encodeURIComponent(columnId)}${query}`,
    ),
  )
}

export async function ruleGeneratorFrontierAudit(rawInput: unknown, actor: string) {
  const input = ruleGeneratorFrontierAuditInputSchema.parse(rawInput)
  return frontierWrite('rule', async () =>
    generatorFrontierSchema.parse(
      await platformAdminRequest(
        `${BASE}/rounds/${input.roundIndex}/frontier/audits/${encodeURIComponent(input.columnId)}`,
        {
          method: 'POST',
          actor,
          body: {
            valid: input.valid,
            invalid_case_ids: input.invalidCaseIds,
            reason: input.reason,
            actor,
            confirmation: input.confirmation,
          },
        },
      ),
    ),
  )
}

export async function ruleGeneratorOracle(rawInput: unknown, actor: string) {
  const input = ruleGeneratorOracleInputSchema.parse(rawInput)
  return frontierWrite('oracle', async () =>
    generatorSinglePassDetailSchema.parse(
      await platformAdminRequest(
        `${BASE}/single-pass/${input.batchIndex}/columns/${encodeURIComponent(input.columnId)}/oracle-ruling`,
        {
          method: 'POST',
          actor,
          body: {
            ruling: input.ruling,
            reason: input.reason,
            actor,
            confirmation: input.confirmation,
          },
        },
      ),
    ),
  )
}

export async function settleGeneratorRoundFrontier(rawInput: unknown, actor: string) {
  const input = settleGeneratorFrontierInputSchema.parse(rawInput)
  return frontierWrite('settle', async () =>
    generatorFrontierSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/frontier/settle`, {
        method: 'POST',
        actor,
        body: { reason: input.reason, actor, confirmation: input.confirmation },
      }),
    ),
  )
}

export async function rerunGeneratorRoundFrontier(rawInput: unknown, actor: string) {
  const input = rerunGeneratorFrontierInputSchema.parse(rawInput)
  return frontierWrite('rerun', async () =>
    generatorFrontierSchema.parse(
      await platformAdminRequest(`${BASE}/rounds/${input.roundIndex}/frontier/rerun`, {
        method: 'POST',
        actor,
        body: {
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
          ...(input.replaceSettled ? { replace_settled: true } : {}),
        },
      }),
    ),
  )
}

export async function fetchGeneratorFrontierAffectedDatasets(rawInput: unknown) {
  const input = listGeneratorFrontierAffectedInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    max_datasets: String(input.maxDatasets),
    include_no_frontier_lane: String(input.includeNoFrontierLane),
  })
  if (input.minRoundIndex !== undefined) params.set('min_round_index', String(input.minRoundIndex))
  if (input.maxRoundIndex !== undefined) params.set('max_round_index', String(input.maxRoundIndex))
  return generatorFrontierAffectedReportSchema.parse(
    await platformAdminRequest(`${BASE}/frontier/affected-datasets?${params}`),
  )
}

export async function reselectGeneratorFrontierAffectedDatasets(rawInput: unknown, actor: string) {
  const input = reselectGeneratorFrontierAffectedInputSchema.parse(rawInput)
  return frontierWrite('reselect', async () =>
    generatorFrontierAffectedReportSchema.parse(
      await platformAdminRequest(`${BASE}/frontier/reselect-affected`, {
        method: 'POST',
        actor,
        body: {
          dry_run: input.dryRun,
          max_datasets: input.maxDatasets,
          ...(input.minRoundIndex !== undefined ? { min_round_index: input.minRoundIndex } : {}),
          ...(input.maxRoundIndex !== undefined ? { max_round_index: input.maxRoundIndex } : {}),
          include_no_frontier_lane: input.includeNoFrontierLane,
          ...(input.submissionIds !== undefined ? { submission_ids: input.submissionIds } : {}),
          reason: input.reason,
          actor,
          ...(input.confirmation !== undefined ? { confirmation: input.confirmation } : {}),
        },
      }),
    ),
  )
}
