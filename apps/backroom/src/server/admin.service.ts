import {
  contributorHotkeyInputSchema, githubAccountInputSchema, githubLinkStatusSchema,
  claStatusSchema, claControlSchema, claSettingsRevisionSchema, claPolicyReadInputSchema, claPolicyWriteInputSchema,
  claPublishInputSchema, claVersionSchema,
  githubRevocationReadInputSchema, githubRevocationWriteInputSchema, githubRevocationControlSchema,
} from '../lib/contributor.schemas'
import '@tanstack/react-start/server-only'
import {
  alphaRao, manualControlSchema, manualPreviewInputSchema, manualPreviewSchema, manualRequestId,
  manualSubmitSchema, manualTransferConfirmation, manualTransferSchema,
} from '../lib/treasury-manual.schemas'

export async function fetchTreasuryManualTransfers() {
  return manualControlSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-manual'))
}

/**
 * MCP twin of previewManualTransfer: same Platform body and actor. Accepts
 * exactly one of integer `amount_rao` or decimal `amount_alpha`, and returns
 * the exact confirmation phrase the Transfer once button asks the operator
 * to type. Preview grants no spending authority (`not_queued`).
 */
export async function previewTreasuryManualTransfer(rawInput: {
  bucket_id: string
  amount_rao?: number
  amount_alpha?: string
  retained_alpha_rao: number
  reason: string
  request_id?: string
}, actor: string) {
  const { amount_rao: amountRao, amount_alpha: amountAlpha, request_id: requestId, ...rest } = rawInput
  if ((amountRao === undefined) === (amountAlpha === undefined)) {
    throw new Error('Provide exactly one of amount_rao or amount_alpha')
  }
  const amount = amountRao ?? alphaRao(amountAlpha!.trim())
  if (amount === null) {
    throw new Error('amount_alpha must be a positive decimal alpha amount with at most 9 fractional digits')
  }
  const body = manualPreviewInputSchema.parse({
    ...rest, amount_rao: amount, request_id: requestId ?? manualRequestId(),
  })
  const preview = manualPreviewSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-manual/preview', {
    method: 'POST', body, actor,
  }))
  return { ...preview, confirmation: manualTransferConfirmation(preview.envelope) }
}

/**
 * MCP twin of queueManualTransfer. manualSubmitSchema refuses any
 * confirmation other than the exact amount-and-destination phrase before a
 * Platform request; the Platform wire literal is then supplied server-side.
 */
export async function queueTreasuryManualTransfer(rawInput: unknown, actor: string) {
  const data = manualSubmitSchema.parse(rawInput)
  return manualTransferSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-manual', {
    method: 'POST', body: { ...data, confirmation: 'TRANSFER SN118 ALPHA ONCE' }, actor,
  }))
}
import { z } from 'zod'
import { treasuryReceiptInputSchema, treasuryReceiptSchema, treasuryReceiptPageSchema, treasuryReceiptPreflightInputSchema, treasuryReceiptPreflightSchema } from '../lib/treasury-receipts.schemas'

export async function recordTreasuryReceipt(rawInput: unknown, actor: string) {
  const { confirmation: _confirmation, ...body } = treasuryReceiptInputSchema.parse(rawInput)
  return treasuryReceiptSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-receipts', {
    // Archive verification has bounded provider fallback. Do not abandon the
    // verified audit write at the ordinary 20s read deadline; no signing occurs.
    method: 'POST', actor, body, timeoutMs: 120_000,
  }))
}

export async function fetchTreasuryReceiptPreflight(rawInput: unknown) {
  const body = treasuryReceiptPreflightInputSchema.parse(rawInput)
  return treasuryReceiptPreflightSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-receipts/preflight', {
    method: 'POST', body, timeoutMs: 120_000,
  }))
}

export async function fetchTreasuryReceipts() {
  return treasuryReceiptPageSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-receipts?limit=100'))
}

import { treasuryGammaLedgerSchema } from '../lib/treasury-gamma-ledger.schemas'

/** Per-epoch Gamma collector readings, validated at the Platform boundary. */
export async function fetchTreasuryLedger(limit: number) {
  return treasuryGammaLedgerSchema.parse(await platformAdminRequest(`/api/v1/admin/treasury-ledger?limit=${limit}`, {
    retries: 1,
  }))
}
import { publicTreasuryApprovalSchema, treasuryActivationPreflightInputSchema, treasuryActivationPreflightSchema, treasuryLedgerReadinessSchema } from '../lib/treasury-ledger.schemas'
import { recordTreasuryRuntimeInputSchema, treasuryRuntimeControlSchema, treasuryRuntimeRevisionSchema } from '../lib/treasury-ledger.schemas'
import { runtimeInterfaceReportInputSchema, runtimeInterfaceReportSchema } from '../lib/runtime-interface.schemas'
import { recordTreasurySettingsInputSchema, treasuryControlSchema, treasuryPreviewInputSchema, treasuryQuoteInputSchema, treasuryQuoteSchema, treasuryRevisionSchema, treasuryRouteImpactBps } from '../lib/treasury.schemas'

export async function previewTreasuryTopup(rawInput: unknown) {
  const input = treasuryPreviewInputSchema.parse(rawInput)
  const [policy, quote] = await Promise.all([
    fetchTreasurySettings(), fetchTreasuryQuote(input),
  ])
  const proposed = policy.effective
  const quoteImpact = treasuryRouteImpactBps(input.route, quote)
  return {
    dry_run: true as const,
    execution_enabled: false as const,
    route: input.route,
    quote,
    policy_revision: policy.revision,
    checks: {
      gm_allocation_proposed: proposed.allocation_version === 2
        ? proposed.service_buckets.some(bucket => bucket.bucket_id === 'gm_credits' && bucket.allocation_bps > 0)
        : proposed.gm_bps > 0,
      single_topup_within_limit: quote.tao_path.amount_rao <= proposed.max_single_topup_rao,
      price_impact_within_limit: quoteImpact <= proposed.max_slippage_bps,
      linked_wallet_verified: false,
      current_payment_instructions_verified: false,
      daily_spend_reconciled: false,
    },
  }
}

export async function fetchTreasuryQuote(rawInput: unknown) {
  const input = treasuryQuoteInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/treasury-quote?source_alpha_rao=${input.sourceAlphaRao}`,
  )
  return treasuryQuoteSchema.parse(payload)
}

export async function fetchTreasurySettings() {
  return treasuryControlSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-settings'))
}

export async function fetchTreasuryObserverSettings(revision: number) {
  const selected = z.number().int().min(1).max(2_147_483_647).parse(revision)
  const row = z.object({
    revision: z.number().int().min(1).max(2_147_483_647),
    checksum: z.string().regex(/^[0-9a-f]{64}$/),
    settings: z.record(z.string(), z.unknown()),
  }).parse(await platformAdminRequest(`/api/v1/admin/treasury-settings/revisions/${selected}`))
  if (row.revision !== selected) throw new Error('Historical treasury revision mismatch')
  return { history: [row] }
}

export async function fetchTreasuryLedgerReadiness() {
  return treasuryLedgerReadinessSchema.parse(
    await platformAdminRequest('/api/v1/admin/treasury-settings/ledger-readiness'),
  )
}

export async function fetchTreasuryRuntime() {
  return treasuryRuntimeControlSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-runtime'))
}

export async function fetchRuntimeInterfaceReport(rawInput: unknown = {}) {
  const input = z.object(runtimeInterfaceReportInputSchema).parse(rawInput)
  const params = new URLSearchParams()
  if (input.block !== undefined) params.set('block', String(input.block))
  const query = params.size ? `?${params.toString()}` : ''
  return runtimeInterfaceReportSchema.parse(
    await platformAdminRequest(`/api/v1/admin/runtime-interface${query}`),
  )
}

export async function recordTreasuryRuntime(rawInput: unknown, actor: string) {
  const input = z.object(recordTreasuryRuntimeInputSchema).parse(rawInput)
  if (input.confirmation !== `GAMMA ${input.mode.toUpperCase()} ${input.expectedPolicyDigest}`
    || (input.mode === 'enforce') !== (input.activationEpoch !== null)) {
    throw new Error('Exact Gamma mode, policy confirmation and epoch required')
  }
  const approval = publicTreasuryApprovalSchema.parse(JSON.parse(input.approvalJson))
  const settings = { version: 1 as const, mode: input.mode, approval,
    approved_policy_digest: input.expectedPolicyDigest,
    collector_policy_digest: input.expectedCollectorPolicyDigest,
    managed_validator_hotkeys: input.managedValidatorHotkeys,
    activation_epoch: input.activationEpoch }
  const result = treasuryRuntimeRevisionSchema.parse(await platformAdminRequest('/api/v1/admin/treasury-runtime', {
    method: 'POST', actor, timeoutMs: 120_000,
    body: { expected_revision: input.expectedRevision, settings, reason: input.reason, confirmation: input.confirmation },
  }))
  if (JSON.stringify(result.settings) !== JSON.stringify(settings)
    || result.parent_revision !== input.expectedRevision) throw new Error('Gamma control response mismatch')
  return result
}

export async function fetchTreasuryActivationPreflight(rawInput: unknown) {
  const input = treasuryActivationPreflightInputSchema.parse(rawInput)
  const approval = publicTreasuryApprovalSchema.parse(JSON.parse(input.approvalJson))
  const payload = await platformAdminRequest('/api/v1/admin/treasury-settings/activation-preflight', {
    method: 'POST',
    body: {
      approval,
      expected_policy_digest: input.expectedPolicyDigest,
      expected_collector_policy_digest: input.expectedCollectorPolicyDigest,
      managed_validator_hotkeys: input.managedValidatorHotkeys ?? [],
    },
  })
  const result = treasuryActivationPreflightSchema.parse(payload)
  if (result.proposed_policy_digest !== input.expectedPolicyDigest
    || result.proposed_collector_policy_digest !== input.expectedCollectorPolicyDigest
    || (input.managedValidatorHotkeys !== undefined
      && JSON.stringify([...result.managed_validator_hotkeys].sort()) !== JSON.stringify([...input.managedValidatorHotkeys].sort()))) {
    throw new Error('Treasury preflight response differs from requested policy')
  }
  return result
}

export async function recordTreasurySettings(rawInput: unknown, actor: string) {
  const input = recordTreasurySettingsInputSchema.parse(rawInput)
  const revision = await platformAdminRequest('/api/v1/admin/treasury-settings', {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      settings: input.settings,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  })
  treasuryRevisionSchema.parse(revision)
  return fetchTreasurySettings()
}

import {
  listV13BenignApprovalsInputSchema,
  v13BenignApprovalLookupInputSchema,
  v13BenignApprovalSchema,
  v13PrivateStatisticsSchema,
  v13ReplayGroupSchema,
  v13ReplayPackageSchema,
  v13ReplayPrivateLookupInputSchema,
  v13ReplayPrivateReceiptSchema,
} from '../lib/v13-private.schemas'

import { v13ReviewClockScheduleSchema } from '../lib/review-clock.schemas'

import {
  conversationAssessmentInputSchema,
  conversationObservationsSchema,
  conversationReportSchema,
  conversationSettingsInputSchema,
  conversationRetryInputSchema,
} from '../lib/conversation.schemas'

import { benchmarkCanarySchema, issueBenchmarkCanaryInputSchema,
  getBenchmarkCanaryInputSchema, cancelBenchmarkCanaryInputSchema, listBenchmarkCanariesInputSchema,
  getOperatorDiagnosticInputSchema, isolateOperatorDiagnosticInputSchema, operatorDiagnosticSchema,
} from '../lib/benchmark-canary.schemas'

export async function getOperatorDiagnostic(rawInput: unknown) {
  const input = getOperatorDiagnosticInputSchema.parse(rawInput)
  return operatorDiagnosticSchema.parse(await platformAdminRequest(
    `/api/v1/admin/operator-diagnostic/${input.agentId}`,
  ))
}

export async function isolateOperatorDiagnostic(actor: string, rawInput: unknown) {
  const input = isolateOperatorDiagnosticInputSchema.parse(rawInput)
  return operatorDiagnosticSchema.parse(await platformAdminRequest(
    `/api/v1/admin/operator-diagnostic/${input.agentId}/isolate`, {
      method: 'POST', actor,
      body: { actor, expected_artifact_sha256: input.expectedArtifactSha256,
        reason: input.reason, confirmation: input.confirmation },
    },
  ))
}

export async function listBenchmarkCanaries(rawInput: unknown) {
  const input = listBenchmarkCanariesInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(`/api/v1/admin/benchmark-canaries?limit=${input.limit}&offset=${input.offset}`)
  return benchmarkCanarySchema.array().parse(payload)
}

export async function getBenchmarkCanary(rawInput: unknown) {
  const input = getBenchmarkCanaryInputSchema.parse(rawInput)
  return benchmarkCanarySchema.parse(await platformAdminRequest(
    `/api/v1/admin/benchmark-canaries/${input.canaryId}`,
  ))
}

export async function issueBenchmarkCanary(actor: string, rawInput: unknown) {
  const input = issueBenchmarkCanaryInputSchema.parse(rawInput)
  return benchmarkCanarySchema.parse(await platformAdminRequest(
    '/api/v1/admin/benchmark-canaries', {
      method: 'POST', actor, timeoutMs: 120_000,
      body: { actor, canary_id: input.canaryId, agent_id: input.agentId,
        bench_version: input.benchVersion, validator_hotkey: input.validatorHotkey,
        slot_id: input.slotId, expected_artifact_sha256: input.expectedArtifactSha256,
        expected_screened_image_sha256: input.expectedScreenedImageSha256,
        expected_active_version: input.expectedActiveVersion,
        reason: input.reason, confirmation: input.confirmation },
    },
  ))
}

export async function cancelBenchmarkCanary(actor: string, rawInput: unknown) {
  const input = cancelBenchmarkCanaryInputSchema.parse(rawInput)
  return benchmarkCanarySchema.parse(await platformAdminRequest(
    `/api/v1/admin/benchmark-canaries/${input.canaryId}/cancel`, {
      method: 'POST', actor,
      body: { actor, reason: input.reason, confirmation: input.confirmation },
    },
  ))
}

import type { operations as PlatformOperations } from '../generated/platform-api'

import {
  validatorWeightDiagnosticsInputSchema,
  validatorWeightDiagnosticsSchema,
} from '../lib/validator-weight.schemas'
import {
  athReviewAuditSchema,
  athReviewQueueInputSchema,
  copyReviewConsoleListSchema,
  copyReviewCurrentComparisonSchema,
  copyReviewListSchema,
  type CopyReviewGeneration,
  athPrecedentListSchema,
  getAthReviewInputSchema,
  openAthReviewInputSchema,
  searchAthPrecedentsInputSchema,
  openAthReviewResponseSchema,
  athRulingsUploadResponseSchema,
  previewAthRulingsBatchInputSchema,
  athRulingsPreviewResponseSchema,
  executeAthRulingsBatchInputSchema,
  athRulingsExecuteResponseSchema,
  resolveCopyReviewInputSchema,
  resolveCopyReviewResponseSchema,
  baselineDiffFileDetailSchema,
  baselineDiffFileInputSchema,
  baselineDiffInputSchema,
  baselineDiffManifestSchema,
  benchmarkRolloutControlSchema,
  ownerAttestationLookupInputSchema,
  ownerAttestationsSchema,
  quarantineContextInputSchema,
  rescreenRejectedSubmissionInputSchema,
  rescreenRejectedSubmissionResponseSchema,
  retryFailedScreeningNowInputSchema,
  retryFailedScreeningNowResponseSchema,
  expireRunningScreeningInputSchema,
  expireRunningScreeningResponseSchema,
  rejectScreeningSubmissionInputSchema,
  rejectScreeningSubmissionResponseSchema,
  amendQuarantineRejectReasonInputSchema,
  amendQuarantineRejectReasonResponseSchema,
  screeningSubmissionFiltersSchema,
  releaseVerifiedV13CourtClearInputSchema,
  releaseVerifiedV13CourtClearResponseSchema,
  resolveScreeningQuarantineInputSchema,
  resolveScreeningQuarantineResponseSchema,
  resolveScreeningDisputeInputSchema,
  resolveScreeningDisputeResponseSchema,
  screeningDisputeListSchema,
  screeningQuarantineBatchContextInputSchema,
  screeningQuarantineBatchContextResponseSchema,
  screeningQuarantineBatchExecuteInputSchema,
  screeningQuarantineBatchExecuteResponseSchema,
  screeningQuarantineBatchPreviewInputSchema,
  screeningQuarantineBatchPreviewResponseSchema,
  screeningQuarantineContextSchema,
  screeningQuarantineListSchema,
  screeningReviewEventListSchema,
  screeningArtifactDownloadInputSchema,
  screeningArtifactInputSchema,
  screeningArtifactSchema,
  archiveChunkSchema,
  ARCHIVE_CHUNK_TIMEOUT_MS,
  screeningFailureDiagnosticInputSchema,
  v13GenerationGroupInputSchema,
  v13GenerationGroupSchema,
  v13GroupPackageSchema,
  screeningFailureDiagnosticSchema,
  adjudicationAttemptsInputSchema,
  adjudicationAttemptsSchema,
  screeningReviewCostInputSchema,
  screeningReviewCostSchema,
  screeningReviewBudgetInputSchema,
  screeningReviewBudgetSchema,
  screeningVerificationReadinessSchema,
  screeningReviewDeadlineDiagnosticSchema,
  screeningSubmissionLookupInputSchema,
  screeningSubmissionSchema,
  screeningSubmissionListSchema,
  summarizeScreeningFailuresInputSchema,
  screeningFailureSummarySchema,
  sourceDiffFileDetailSchema,
  sourceDiffFileInputSchema,
  sourceDiffInputSchema,
  sourceDiffManifestSchema,
  lineageSourceDiffInputSchema,
  screeningReviewLineageInputSchema,
  screeningReviewLineageSchema,
  lineageSourceDiffFileInputSchema,
  sourceExcerptInputSchema,
  sourceExcerptSchema,
  sourceListingInputSchema,
  sourceListingSchema,
  sourceSearchInputSchema,
  sourceSearchResultSchema,
  unavailableCopyReviewComparison,
  validatorAssignmentListSchema,
  validatorAssignmentListInputSchema,
  releaseValidatorAssignmentInputSchema,
  releaseValidatorAssignmentResponseSchema,
  retryValidationInputSchema,
  retryValidationResponseSchema,
  withdrawValidationInputSchema,
  withdrawValidationResponseSchema,
  evictValidationInputSchema,
  evictValidationResponseSchema,
  reinstateValidationInputSchema,
  reinstateValidationResponseSchema,
  validatorScoreReplacementLookupInputSchema,
  validatorScoreReplacementDetailSchema,
  replaceValidatorScoreInputSchema,
  replaceValidatorScoreResponseSchema,
  releaseValidatorScoreRetestInputSchema,
  releaseValidatorScoreRetestResponseSchema,
  queueValidatorScoreRetestsInputSchema,
  queueValidatorScoreRetestsResponseSchema,
  scoreOutlierFiltersSchema,
  scoreOutlierListSchema,
  v9ContractRetestFiltersSchema,
  v9ContractRetestListSchema,
  validationRetryDetailSchema,
  validationRetryLookupInputSchema,
  listStuckSubmissionsInputSchema,
  stuckSubmissionsListSchema,
  listLeaseRevocationsInputSchema,
  leaseRevocationsListSchema,
  batchRetryValidationInputSchema,
  batchRetryValidationResponseSchema,
  agentScoringReadinessInputSchema,
  agentScoringReadinessSchema,
  benchmarkContractRefreshLookupInputSchema,
  benchmarkContractRefreshDetailSchema,
  refreshBenchmarkContractInputSchema,
  refreshBenchmarkContractResponseSchema,
  screenedImageRebuildLookupInputSchema,
  screenedImageRebuildDetailSchema,
  rebuildScreenedImageInputSchema,
  rebuildScreenedImageResponseSchema,
  benchmarkContractMigrationLookupInputSchema,
  benchmarkContractMigrationDetailSchema,
  migrateBenchmarkContractInputSchema,
  migrateBenchmarkContractResponseSchema,
  benchmarkRolloutQualificationLookupInputSchema,
  benchmarkRolloutQualificationDetailSchema,
  qualifyBenchmarkRolloutInputSchema,
  qualifyBenchmarkRolloutResponseSchema,
  expandBenchmarkRolloutInputSchema,
  expandBenchmarkRolloutResponseSchema,
  startBenchmarkRolloutInputSchema,
  supersedeBenchmarkRolloutInputSchema,
  selectActiveBenchmarkInputSchema,
  applyScreenerReviewSettingsInputSchema,
  rotateScreenerPolicyManifestInputSchema,
  efficiencyBonusSettingsControlSchema,
  efficiencyBonusSettingsRevisionSchema,
  setEfficiencyBonusSettingsInputSchema,
  agentEmissionEligibilityInputSchema,
  agentEmissionEligibilitySchema,
  burnSettingsControlSchema,
  gammaRouteControlSchema,
  gammaRouteSettingsRevisionSchema,
  setGammaRouteSettingsInputSchema,
  cleanBoardSettingsControlSchema,
  cleanBoardSettingsRevisionSchema,
  setCleanBoardSettingsInputSchema,
  trackShareSettingsControlSchema,
  trackShareSettingsRevisionSchema,
  setTrackShareSettingsInputSchema,
  emissionAllocationControlSchema,
  emissionAllocationRevisionSchema,
  setEmissionAllocationInputSchema,
  emissionEligibilityControlSchema,
  burnSettingsRevisionSchema,
  setBurnSettingsInputSchema,
  continualRetestSettingsForPlatform,
  ledgerEpochSnapshotsSchema,
  parseContinualRetestSettingsControl,
  setContinualRetestSettingsInputSchema,
  inferenceConcurrencySettingsControlSchema,
  decisionLaneStatusSchema,
  inferenceFailureTaxonomySchema,
  inferenceRuntimeMetricsSchema,
  inferenceGrantCostsSchema,
  inferenceLedgerCostDistributionSchema,
  sourceReviewQueueSloSchema,
  athReviewQueueSloSchema,
  validatorCapacitySummarySchema,
  validatorRequestOutcomeSummarySchema,
  apiSaturationSchema,
  harnessMemoryListSchema,
  agentHarnessMemorySchema,
  outlierEscalationDryRunInputSchema,
  outlierEscalationDryRunSchema,
  outlierEscalationInputSchema,
  outlierEscalationSchema,
  transformAuditInputSchema,
  transformAuditSchema,
  quorumIntegrityInputSchema,
  quorumIntegritySchema,
  transcriptMirrorSettingsSchema,
  claimProvenanceCasesInputSchema,
  claimProvenanceCasesSchema,
  queuePolicySettingsControlSchema,
  setInferenceConcurrencySettingsInputSchema,
  scoringLeaseSettingsControlSchema,
  setScoringLeaseSettingsInputSchema,
  runtimeProfileArtifactSchema,
  runtimeProfileCaptureInputSchema,
  runtimeProfileDownloadSchema,
  runtimeProfileLookupInputSchema,
  setQueuePolicySettingsInputSchema,
  screenerPolicyActivationViewSchema,
  scoredPolicyRescreenViewSchema,
  restoreScoredScreeningSnapshotInputSchema,
  restoreScoredScreeningSnapshotResponseSchema,
  VALIDATOR_SLOT_SETTINGS_SCOPE,
  validatorSlotSettingsControlSchema,
  validatorIssuanceConfirmation,
  setValidatorIssuancePauseInputSchema,
  setValidatorSlotSettingsInputSchema,
  validatorFleetSchema,
  validatorFleetObservabilitySchema,
  artifactReleaseControlSchema,
  submissionSettingsControlSchema,
  canonicalCompetitionFees,
  hotkeyBanControlSchema,
  hotkeyBanListSchema,
  hotkeyBanLookupInputSchema,
  hotkeyUnbanResponseSchema,
  unbanHotkeyInputSchema,
  screenerReviewControlSchema,
  screenerReviewRevisionSchema,
  screenerFanoutShadowInputSchema,
  screenerFanoutShadowResponseSchema,
  l2ReportCanaryLookupInputSchema,
  l2ReportCanaryPreflightInputSchema,
  l2ReportCanaryPreflightViewSchema,
  scheduleL2ReportCanaryInputSchema,
  l2ReportCanaryViewSchema,
  canonicalStarterPreflightSchema,
  registerCanonicalStarterInputSchema,
  reviewCanonicalStarterInputSchema,
  scheduleCanonicalStarterInputSchema,
  screenerPolicyManifestControlSchema,
  copyCourtControlSchema,
  applyCopyCourtSettingsInputSchema,
  copyCourtRevisionSchema,
  copyCourtRecommendationListSchema,
  copyCourtRecommendationsInputSchema,
  applyUnreleasedCopySettingsInputSchema,
  unreleasedCopySettingsRevisionResponseSchema,
  unreleasedCopySettingsSchema,
  unreleasedCopySignalInputSchema,
  unreleasedCopySignalListSchema,
  unreleasedCopySignalSchema,
  unreleasedCopySignalsInputSchema,
  copyCourtTriagePreviewInputSchema,
  copyCourtTriagePreviewSchema,
  confirmationSeedAnchorListSchema,
  confirmationSeedAnchorsInputSchema,
  screenerCapacityViewSchema,
  screeningInfraRetryViewSchema,
  type ScreeningInfraRetryOutcome,
  createScreenerBootstrapGrantInputSchema,
  screenerBootstrapGrantResponseSchema,
  screenerProviderSettingsControlSchema,
  setScreenerProviderSettingsInputSchema,
  setScreenerNodeChannelSettingsInputSchema,
  setScreenerNodeReplayCapacityInputSchema,
  replayProcessReadinessSchema,
  registerReplayProcessKeyInputSchema,
  revokeReplayProcessKeyInputSchema,
  screenerNodeChannelSettingsControlSchema,
  retryTrustedImageBuildInputSchema,
  trustedImageBuildSchema,
  inferenceRouteCalibrationInputSchema,
  inferenceRoutingInventorySchema,
  inferenceRoutingPolicyInputSchema,
  updateArtifactReleaseSettingsInputSchema,
  updateSubmissionSettingsInputSchema,
  agentScoresInputSchema,
  agentScoresLookupInputSchema,
  agentScoresDetailSchema,
  continualRetestDiagnosticInputSchema,
  continualRetestDiagnosticSchema,
  agentScoreHistorySchema,
  ownerFootprintLookupInputSchema,
  ownerFootprintSchema,
  ownerFootprintDetailSchema,
  publicAgentScoresSchema,
  leaderboardRolloutPromotionSchema,
  publicLeaderboardSchema,
  publicSubmissionPipelineSchema,
  scoreLeaderboardInputSchema,
  scoreLeaderboardPageSchema,
  type PublicLeaderboardEntry,
  type PublicSubmissionPipeline,
  authorizeConfirmationBundleRetestInputSchema,
  confirmationBundleDetailInputSchema,
  confirmationBundleListInputSchema,
  confirmationBundleListSchema,
  confirmationBundleRetestResponseSchema,
  confirmationBundleSettingsControlSchema,
  confirmationBundleViewSchema,
  setConfirmationBundleSettingsInputSchema,
  listInferenceTracesInputSchema,
  traceObjectListSchema,
  traceDownloadUrlInputSchema,
  traceDownloadUrlSchema,
  peekInferenceTraceInputSchema,
  tracePeekResponseSchema,
} from '../lib/admin.schemas'
import {
  CONFIRMATION_LANE_STATES,
  diagnoseConfirmationLane,
  type ConfirmationLanePage,
} from './confirmation-lane-diagnosis'
import {
  PlatformAdminError,
  hasPlatformAdminAuth,
  isPlatformPublicNotFound,
  operatorProofConfigured,
  platformAdminBinaryRequest,
  platformAdminRequest,
  platformPublicRequest,
} from './ditto.server'
import { NothingAppliedError, platformAdminWrite } from './platform-write'
import {
  submissionTermsReadSchema,
  submissionTermsSchema,
} from '../lib/submission-terms.schemas'
import { adminReadmissionsSchema, listReadmissionsInputSchema } from '../lib/readmission.schemas'
import {
  competitionImprovementMetricsInputSchema,
  competitionImprovementMetricsSchema,
} from '../lib/competition-improvement.schemas'
import {
  admitStrandedSubmissionInputSchema,
  benchSwitchCarryoverInputSchema,
  benchSwitchCarryoverSchema,
  strandedAdmissionResponseSchema,
  strandedAdmissionsInputSchema,
  strandedAdmissionsSchema,
  strandedPreviousEraInputSchema,
  strandedPreviousEraSchema,
} from '../lib/benchmark-era-stranded.schemas'
import { minerFeeSummarySchema } from '../lib/miner-fees'
import {
  ownerCooldownLookupSchema,
  ownerCooldownsInputSchema,
  ownerCooldownsSchema,
  revokeOwnerCooldownConfirmation,
  revokeOwnerCooldownInputSchema,
  setOwnerCooldownConfirmation,
  setOwnerCooldownInputSchema,
} from '../lib/owner-submission-cooldown.schemas'
import {
  submissionDepositAddressControlSchema,
  updateSubmissionDepositAddressInputSchema,
} from '../lib/submission-deposit-address'
import { deriveRequestId } from '../lib/idempotency'

/**
 * Longer than the platform's own read budget for this endpoint, on purpose.
 * The platform bounds the read and answers with a named 503 when it overruns;
 * aborting first would replace that diagnosis with a bare client-side abort,
 * which is precisely how this page once sent an operator hunting for a missing
 * endpoint and a bad admin token while the real problem was read latency.
 */
const ROLLOUT_STATUS_TIMEOUT_MS = 25_000

/** Turn a failed rollout-status read into copy that names the real dependency. */
export function benchmarkRolloutStatusError(error: unknown) {
  if (!(error instanceof PlatformAdminError)) return error
  if (error.failure === 'timeout') {
    return new Error(
      `${error.message} The endpoint answered other requests, so this is ` +
        'platform read latency, not the admin token and not a missing route. ' +
        'Retry; if it persists, check the platform API and its database.',
    )
  }
  if (error.failure === 'auth') {
    return new Error(
      `The platform API rejected Backroom's admin token (${error.status}): ` +
        `${error.message} Check DITTO_ADMIN_SIGNING_KEY or DITTO_ADMIN_API_TOKEN in the Worker secrets.`,
    )
  }
  if (error.failure === 'server') {
    return new Error(
      `The platform API failed while reading the rollout status ` +
        `(${error.status}): ${error.message}`,
    )
  }
  return new Error(error.message)
}

export async function fetchBenchmarkRolloutControl() {
  let payload: unknown
  try {
    payload = await platformAdminRequest('/api/v1/admin/benchmark-rollout', {
      timeoutMs: ROLLOUT_STATUS_TIMEOUT_MS,
      // One bounded retry. The read is idempotent and starts nothing, so a
      // transient timeout costs a second attempt rather than a dead page.
      retries: 1,
    })
  } catch (error) {
    throw benchmarkRolloutStatusError(error)
  }
  return benchmarkRolloutControlSchema.parse(payload)
}

export async function fetchMinerFeeSummary() {
  const payload = await platformAdminRequest('/api/v1/admin/miner-fees')
  return minerFeeSummarySchema.parse(payload)
}

export async function fetchMinerFeeCsv() {
  const { bytes } = await platformAdminBinaryRequest(
    '/api/v1/admin/miner-fees/export.csv',
    { maxBytes: 16 * 1024 * 1024 },
  )
  const csv = new TextDecoder().decode(bytes)
  if (!csv.startsWith('timestamp_utc,')) {
    throw new Error('The platform returned an invalid miner fee export')
  }
  return csv
}

const SUBMISSION_DEPOSIT_ADDRESS_PATH = '/api/v1/admin/submission-deposit-address'

export async function fetchSubmissionDepositAddressControl() {
  const payload = await platformAdminRequest(SUBMISSION_DEPOSIT_ADDRESS_PATH)
  return submissionDepositAddressControlSchema.parse(payload)
}

export async function updateSubmissionDepositAddress(actor: string, rawInput: unknown) {
  const input = updateSubmissionDepositAddressInputSchema.parse(rawInput)
  await platformAdminRequest(SUBMISSION_DEPOSIT_ADDRESS_PATH, {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      payment_address: input.paymentAddress,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return fetchSubmissionDepositAddressControl()
}

export async function fetchInferenceRoutes() {
  const payload = await platformAdminRequest('/api/v1/admin/inference-routes', {
    // Inventory is small. Keep a longer budget so a cold Platform still
    // renders if listing ever grows past the default 20s client abort.
    timeoutMs: 60_000,
    retries: 1,
  })
  return inferenceRoutingInventorySchema.parse(payload)
}

export async function updateInferenceRoutingPolicy(actor: string, rawInput: unknown) {
  const input = inferenceRoutingPolicyInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/inference-routes/policy/${encodeURIComponent(input.model)}`,
    {
      method: 'PUT',
      actor,
      body: {
        enabled: input.enabled,
        expected_revision: input.expectedRevision,
        speed_weight: input.speedWeight,
        cost_weight: input.costWeight,
        exploration_weight: input.explorationWeight,
        exploration_ticket_budget: input.explorationTicketBudget,
        min_tool_accuracy: input.minToolAccuracy,
        min_composite: input.minComposite,
        min_calibration_samples: input.minCalibrationSamples,
        max_error_rate: input.maxErrorRate,
        max_timeout_rate: input.maxTimeoutRate,
        cooldown_seconds: input.cooldownSeconds,
        ewma_alpha: input.ewmaAlpha,
        confirmation: input.confirmation,
      },
    },
  )
  return fetchInferenceRoutes()
}

export async function calibrateInferenceRoute(actor: string, rawInput: unknown) {
  const input = inferenceRouteCalibrationInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/inference-routes/${encodeURIComponent(input.profileRevision)}/calibration`,
    {
      method: 'POST',
      actor,
      body: {
        model: input.model,
        provider: input.provider,
        expected_revision: input.expectedRevision,
        action: input.action,
        manifest_sha256: input.manifestSha256,
        tool_accuracy: input.toolAccuracy,
        composite: input.composite,
        sample_count: input.sampleCount,
        confirmation: input.confirmation,
      },
    },
  )
  return fetchInferenceRoutes()
}

export async function startBenchmarkRollout(actor: string, rawInput: unknown) {
  const input = startBenchmarkRolloutInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/${input.desiredVersion}`,
    {
      method: 'POST',
      actor,
      // Starting a rollout renders and pins five target-version datasets before
      // committing the snapshot. Keep ordinary admin calls fail-fast, but allow
      // this intentionally long-running, idempotent operation to finish.
      timeoutMs: 120_000,
      body: {
        actor,
        reason: input.reason,
        confirmation: input.confirmation,
        expected_active_version: input.expectedActiveVersion,
      },
    },
  )
  return fetchBenchmarkRolloutControl()
}

export async function expandBenchmarkRollout(actor: string, rawInput: unknown) {
  const input = expandBenchmarkRolloutInputSchema.parse(rawInput)
  type ExpandRequest = PlatformOperations['expand_rollout_api_v1_admin_benchmark_rollout__desired_version__expand_post']['requestBody']['content']['application/json']
  const payload = await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/${input.desiredVersion}/expand`,
    {
      method: 'POST',
      actor,
      // Expansion may render and pin several target-version datasets before
      // committing the guarded suffix, just like rollout start.
      timeoutMs: 120_000,
      body: {
        actor,
        reason: input.reason,
        confirmation: input.confirmation,
        expected_active_version: input.expectedActiveVersion,
        expected_current_target: input.expectedCurrentTarget,
        new_target: input.newTarget,
      } satisfies ExpandRequest,
    },
  )
  return expandBenchmarkRolloutResponseSchema.parse(payload)
}

export async function supersedeBenchmarkRollout(actor: string, rawInput: unknown) {
  const input = supersedeBenchmarkRolloutInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/${input.desiredVersion}/supersede`,
    {
      method: 'POST',
      actor,
      body: {
        actor,
        reason: input.reason,
        confirmation: input.confirmation,
      },
    },
  )
  return fetchBenchmarkRolloutControl()
}

export async function selectActiveBenchmark(actor: string, rawInput: unknown) {
  const input = selectActiveBenchmarkInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/${input.desiredVersion}/select-active`,
    {
      method: 'POST',
      actor,
      body: {
        actor,
        reason: input.reason,
        confirmation: input.confirmation,
        expected_active_version: input.expectedActiveVersion,
      },
    },
  )
  return fetchBenchmarkRolloutControl()
}

export async function fetchScreenerReviewControl() {
  const payload = await platformAdminRequest('/api/v1/admin/screener-review-settings')
  return screenerReviewControlSchema.parse(payload)
}

export async function fetchScreenerFanoutShadow(rawInput: unknown = {}) {
  const input = screenerFanoutShadowInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  if (input.status !== undefined) params.set('status', input.status)
  params.set('limit', String(input.limit))
  params.set('offset', String(input.offset))
  const payload = await platformAdminRequest(
    `/api/v1/admin/screener-fanout-shadow?${params.toString()}`,
  )
  return screenerFanoutShadowResponseSchema.parse(payload)
}

export async function fetchL2ReportCanary(rawInput: unknown) {
  const input = l2ReportCanaryLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screener-l2-report-canaries/${input.canaryId}`,
  )
  return l2ReportCanaryViewSchema.parse(payload)
}

export async function fetchL2ReportCanaryPreflight(rawInput: unknown) {
  const input = l2ReportCanaryPreflightInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  if (input.artifactSha256 !== undefined) params.set('artifact_sha256', input.artifactSha256)
  if (input.expectedAgentStatus !== undefined) {
    params.set('expected_agent_status', input.expectedAgentStatus)
  }
  if (input.expectedScoreCount !== undefined) {
    params.set('expected_score_count', String(input.expectedScoreCount))
  }
  if (input.historicalRulingKind !== undefined) {
    params.set('historical_ruling_kind', input.historicalRulingKind)
  }
  if (input.historicalRulingId !== undefined) {
    params.set('historical_ruling_id', input.historicalRulingId)
  }
  const query = params.toString()
  const payload = await platformAdminRequest(
    `/api/v1/admin/screener-l2-report-canaries/preflight/${input.agentId}/${input.sourceAttemptId}${query ? `?${query}` : ''}`,
  )
  return l2ReportCanaryPreflightViewSchema.parse(payload)
}

export async function scheduleL2ReportCanary(rawInput: unknown, actor: string) {
  const input = scheduleL2ReportCanaryInputSchema.parse(rawInput)
  const pinned = input.reviewSettingsRevision !== undefined
  // Platform ignores unknown request fields, so a pin sent on the plain route
  // to a build that predates pins would queue the canary under the node's
  // posture. A pin therefore travels only on its own route. A build without
  // that route answers 405 (the path matches GET /{canary_id}) or 404 during
  // routing and queues nothing; the route itself never answers 404.
  const path = `/api/v1/admin/screener-l2-report-canaries${pinned ? '/pinned' : ''}`
  let payload: unknown
  try {
    payload = await platformAdminRequest(path, {
      method: 'POST',
      actor,
      body: {
        request_id: input.requestId,
        agent_id: input.agentId,
        source_attempt_id: input.sourceAttemptId,
        artifact_sha256: input.artifactSha256,
        policy_version: 13,
        expected_agent_status: input.expectedAgentStatus,
        expected_score_count: input.expectedScoreCount,
        target_node_id: input.targetNodeId,
        review_label: input.reviewLabel,
        run_mode: input.runMode,
        historical_ruling_kind: input.historicalRulingKind,
        historical_ruling_id: input.historicalRulingId,
        ...(pinned ? { review_settings_revision: input.reviewSettingsRevision } : {}),
        confirm_report_only: true,
      },
    })
  } catch (error) {
    if (
      pinned &&
      error instanceof PlatformAdminError &&
      (error.status === 404 || error.status === 405)
    ) {
      throw new Error(
        'This Platform build does not support canary review settings pins yet, so nothing was queued. ' +
          'Retry reviewSettingsRevision after Platform is deployed with POST /admin/screener-l2-report-canaries/pinned.',
      )
    }
    throw error
  }
  return l2ReportCanaryViewSchema.parse(payload)
}

export async function fetchCanonicalStarterPreflight(actor: string) {
  const payload = await platformAdminRequest(
    '/api/v1/admin/screener-l2-report-canaries/fixture/preflight',
  )
  const preflight = canonicalStarterPreflightSchema.parse(payload)
  const backroomConfigured = operatorProofConfigured()
  let match: 'not_verified' | 'verified' | 'rejected' | 'unavailable' = 'not_verified'
  if (backroomConfigured && preflight.operator_proof_configured === true) {
    try {
      const proof = await platformAdminRequest(
        '/api/v1/admin/screener-l2-report-canaries/fixture/operator-proof/preflight',
        { method: 'POST', actor, operatorProof: true, body: {} },
      )
      z.object({ verified: z.literal(true) }).parse(proof)
      match = 'verified'
    } catch (error) {
      if (error instanceof PlatformAdminError && error.status === 403) match = 'rejected'
      else match = 'unavailable'
    }
  }
  return {
    ...preflight,
    backroom_operator_proof_configured: backroomConfigured,
    operator_proof_match: match,
    can_schedule: preflight.can_schedule && match === 'verified',
  }
}

export async function registerCanonicalStarter(rawInput: unknown, actor: string) {
  const input = registerCanonicalStarterInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    '/api/v1/admin/screener-l2-report-canaries/fixture/register',
    {
      method: 'POST', actor, operatorProof: true,
      body: { request_id: input.requestId, target_node_id: input.targetNodeId, confirm_report_only: true },
    },
  )
  return l2ReportCanaryViewSchema.parse(payload)
}

export async function reviewCanonicalStarter(rawInput: unknown, actor: string) {
  const input = reviewCanonicalStarterInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screener-l2-report-canaries/fixture/${input.canaryId}/review`,
    {
      method: 'POST', actor, operatorProof: true,
      body: {
        reviewer_evidence_sha256: input.reviewerEvidenceSha256,
        reviewed_archive_sha256: input.reviewedArchiveSha256,
        reviewed_dockerfile_sha256: input.reviewedDockerfileSha256,
        built_image_digest: input.builtImageDigest,
        reviewer_evidence_url: input.reviewerEvidenceUrl,
        confirm_candidate_review: true,
      },
    },
  )
  return l2ReportCanaryViewSchema.parse(payload)
}

export async function scheduleCanonicalStarter(rawInput: unknown, actor: string) {
  const input = scheduleCanonicalStarterInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screener-l2-report-canaries/fixture/${input.canaryId}/schedule`,
    { method: 'POST', actor, operatorProof: true, body: { confirm_report_only: true } },
  )
  return l2ReportCanaryViewSchema.parse(payload)
}

export async function fetchCopyCourtControl() {
  const payload = await platformAdminRequest('/api/v1/admin/copy-court/settings')
  return copyCourtControlSchema.parse(payload)
}

export async function fetchConfirmationSeedAnchors(rawInput: unknown) {
  const input = confirmationSeedAnchorsInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  if (input.benchVersion !== undefined) {
    params.set('bench_version', String(input.benchVersion))
  }
  params.set('limit', String(input.limit))
  const payload = await platformAdminRequest(
    `/api/v1/admin/confirmation-seed-anchors?${params.toString()}`,
  )
  return confirmationSeedAnchorListSchema.parse(payload)
}

export async function fetchCopyCourtRecommendations(rawInput: unknown) {
  const input = copyCourtRecommendationsInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  params.set('pending_only', String(input.pendingOnly))
  if (input.agentId !== undefined) params.set('agent_id', input.agentId)
  params.set('limit', String(input.limit))
  params.set('offset', String(input.offset))
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-court/recommendations?${params.toString()}`,
  )
  return copyCourtRecommendationListSchema.parse(payload)
}

export async function fetchUnreleasedCopySignal(rawInput: unknown) {
  const input = unreleasedCopySignalInputSchema.parse(rawInput)
  const params = new URLSearchParams({ live: String(input.live) })
  const payload = await platformAdminRequest(
    `/api/v1/admin/unreleased-copy/agents/${encodeURIComponent(input.agentId)}?${params.toString()}`,
  )
  return unreleasedCopySignalSchema.parse(payload)
}

export async function fetchCompetitionImprovementMetrics(rawInput: unknown) {
  const input = competitionImprovementMetricsInputSchema.parse(rawInput)
  const params = new URLSearchParams()
  if (input.benchVersion !== undefined) params.set('bench_version', String(input.benchVersion))
  if (input.since !== undefined) params.set('since', input.since)
  const query = params.toString()
  const payload = await platformAdminRequest(
    `/api/v1/admin/competition-improvement/metrics${query ? `?${query}` : ''}`,
  )
  return competitionImprovementMetricsSchema.parse(payload)
}

export async function fetchUnreleasedCopySignals(rawInput: unknown) {
  const input = unreleasedCopySignalsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    flagged_only: String(input.flaggedOnly),
    min_score: String(input.minScore),
    limit: String(input.limit),
    offset: String(input.offset),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/unreleased-copy/signals?${params.toString()}`,
  )
  return unreleasedCopySignalListSchema.parse(payload)
}

export async function fetchUnreleasedCopySettings() {
  const payload = await platformAdminRequest('/api/v1/admin/unreleased-copy/settings')
  return unreleasedCopySettingsSchema.parse(payload)
}

export async function applyUnreleasedCopySettings(actor: string, rawInput: unknown) {
  const input = applyUnreleasedCopySettingsInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/unreleased-copy/settings', {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      settings: { mode: input.mode, threshold: input.threshold },
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return unreleasedCopySettingsRevisionResponseSchema.parse(payload)
}

export async function fetchCopyCourtTriagePreview(rawInput: unknown, actor: string) {
  const input = copyCourtTriagePreviewInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-court/triage/${encodeURIComponent(input.agentId)}/preview`,
    { actor },
  )
  return copyCourtTriagePreviewSchema.parse(payload)
}

export async function applyCopyCourtSettings(actor: string, rawInput: unknown) {
  const input = applyCopyCourtSettingsInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/copy-court/settings', {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      settings: input.settings,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return copyCourtRevisionSchema.parse(payload)
}

export async function fetchScreenerPolicyManifestControl() {
  const control = await fetchScreenerReviewControl()
  const currentRevisions = new Set(control.current.map((revision) => revision.revision))
  return screenerPolicyManifestControlSchema.parse({
    current: control.policy_manifests.filter((manifest) => currentRevisions.has(manifest.revision)),
    history: control.policy_manifests,
    applied_instances: control.applied_instances,
  })
}

export async function fetchScreenerCapacity() {
  const payload = await platformAdminRequest('/api/v1/admin/screener-capacity')
  return screenerCapacityViewSchema.parse(payload)
}

const databaseBackupObjectSchema = z.object({
  key: z.string(), size: z.number().int().nonnegative(), last_modified: z.string(),
})
export const databaseBackupStatusSchema = z.object({
  observed_at: z.string(),
  bucket: z.literal('ditto-platform-pg-backups'),
  backup_status: z.enum(['disabled', 'unavailable', 'missing', 'stale', 'fresh']),
  daily: z.array(databaseBackupObjectSchema),
  monthly: z.array(databaseBackupObjectSchema),
  hours_since_last_success: z.number().nonnegative().nullable(),
  manifest: z.object({
    format_version: z.literal(1), database: z.literal('ditto_platform_prod'),
    server_version: z.string(), server_version_num: z.number().int(),
    pg_dump_version: z.string(), database_bytes: z.number().nonnegative(),
    alembic_version: z.string(), row_counts: z.record(z.string(), z.number().int()),
    started_at: z.string(), completed_at: z.string(),
    objects: z.array(z.object({
      name: z.string(), sha256: z.string(), size: z.number().int().nonnegative(),
    })),
  }).nullable(),
  snapshot_status: z.enum(['unavailable', 'missing', 'present']),
  newest_snapshot: z.object({
    name: z.string(), created_at: z.string(), status: z.string(), disk_size_gb: z.number(),
  }).nullable(),
})

export async function fetchDatabaseBackupStatus() {
  return databaseBackupStatusSchema.parse(
    await platformAdminRequest('/api/v1/admin/database-backup-status', { timeoutMs: 60_000 }),
  )
}

// Pylon ages its recent-neurons cache by write time, so only the snapshot's
// block shows a refresh that read a lagging node (SN-463).
export const registrationFreshnessSchema = z.object({
  netuid: z.number().int(),
  generated_at: z.string(),
  snapshot_block: z.number().int().nonnegative(),
  snapshot_observed_at: z.string(),
  finalized_block: z.number().int().nullable(),
  finalized_block_error: z.string().nullable(),
  snapshot_lag_blocks: z.number().int().nullable(),
  lag_reconcile_threshold_blocks: z.number().int(),
  lag_check_interval_seconds: z.number().nullable(),
  chain_registrations: z.object({
    block: z.number().int().nonnegative(),
    block_timestamp: z.string().nullable(),
    provider: z.string(),
    observed_at: z.string(),
  }).nullable(),
  serving_registrations_block: z.number().int(),
  changes: z.array(z.object({
    uid: z.number().int().nonnegative(),
    pylon_hotkey: z.string().nullable(),
    chain_hotkey: z.string().nullable(),
  })),
})

export async function fetchRegistrationFreshness() {
  return registrationFreshnessSchema.parse(
    await platformAdminRequest('/api/v1/admin/registration-freshness'),
  )
}

export async function fetchScreeningInfraRetries() {
  const payload = await platformAdminRequest('/api/v1/admin/screening-infra-retries')
  return screeningInfraRetryViewSchema.parse(payload)
}

/** Never throws: the capacity page renders without this view, but the message
 * and HTTP status must stay visible rather than collapse into "unavailable". */
export async function readScreeningInfraRetries(): Promise<ScreeningInfraRetryOutcome> {
  try {
    return { ok: true, view: await fetchScreeningInfraRetries() }
  } catch (error) {
    return {
      ok: false,
      status: error instanceof PlatformAdminError ? error.status : null,
      // A schema-parse failure message can be long; the head names the field.
      message: (error instanceof Error ? error.message : 'Unknown error reading infrastructure retries.').slice(0, 400),
    }
  }
}

export async function createScreenerBootstrapGrant(actor: string, rawInput: unknown) {
  const input = createScreenerBootstrapGrantInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/screener-bootstrap-grants', {
    method: 'POST',
    actor,
    body: {
      environment: 'prod',
      node_id: input.nodeId,
      provider: input.provider,
      provider_resource_id: input.providerResourceId,
      image_reference: input.imageReference,
      expected_controller_epoch: input.expectedControllerEpoch,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return screenerBootstrapGrantResponseSchema.parse(payload)
}

export async function retryTrustedImageBuild(rawInput: unknown, actor: string) {
  const input = retryTrustedImageBuildInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/trusted-image-builds/${encodeURIComponent(input.buildId)}/retry`,
    {
      method: 'POST',
      actor,
      body: {
        expected_status: input.expectedStatus,
        expected_attempt_count: input.expectedAttemptCount,
        reason: input.reason,
      },
    },
  )
  return trustedImageBuildSchema.parse(payload)
}

export async function updateScreenerProviderSettings(actor: string, rawInput: unknown) {
  const input = setScreenerProviderSettingsInputSchema.parse(rawInput)
  await platformAdminRequest('/api/v1/admin/screener-provider-settings', {
    method: 'POST',
    actor,
    body: {
      environment: 'prod',
      expected_revision: input.expectedRevision,
      settings: input.settings,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  const payload = await platformAdminRequest('/api/v1/admin/screener-provider-settings')
  return screenerProviderSettingsControlSchema.parse(payload)
}

export async function updateScreenerNodeChannelSettings(actor: string, rawInput: unknown) {
  const input = setScreenerNodeChannelSettingsInputSchema.parse(rawInput)
  const path = `/api/v1/admin/screener-nodes/${encodeURIComponent(input.nodeId)}/channel-settings`
  await platformAdminRequest(path, {
    method: 'POST',
    actor,
    body: {
      environment: 'prod',
      expected_revision: input.expectedRevision,
      settings: input.settings,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  const payload = await platformAdminRequest(path)
  return screenerNodeChannelSettingsControlSchema.parse(payload)
}

export async function updateScreenerNodeReplayCapacity(actor: string, rawInput: unknown) {
  const input = setScreenerNodeReplayCapacityInputSchema.parse(rawInput)
  await platformAdminRequest(
    `/api/v1/admin/screener-nodes/${input.nodeId}/verification-replay-capacity`,
    {
      method: 'POST',
      actor,
      body: {
        environment: 'prod',
        expected_hotkey: input.expectedHotkey,
        expected_status: input.expectedStatus,
        expected_capacity: input.expectedCapacity,
        capacity: input.capacity,
        reason: input.reason,
        confirmation: input.confirmation,
      },
    },
  )
  return fetchScreenerCapacity()
}

const REPLAY_PROCESS_PATH =
  '/api/v1/admin/screening-verification-replays/process-keys/subnet-screener-2'

export async function fetchReplayProcessReadiness() {
  return replayProcessReadinessSchema.parse(await platformAdminRequest(REPLAY_PROCESS_PATH))
}

export async function registerReplayProcessKey(actor: string, rawInput: unknown) {
  const input = registerReplayProcessKeyInputSchema.parse(rawInput)
  await platformAdminRequest(REPLAY_PROCESS_PATH, {
    method: 'POST', actor,
    body: {
      expected_hotkey: input.expectedHotkey,
      instance_id: 'subnet-screener-2-worker-1',
      public_key_hex: input.publicKeyHex,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  })
  return fetchReplayProcessReadiness()
}

export async function revokeReplayProcessKey(actor: string, rawInput: unknown) {
  const input = revokeReplayProcessKeyInputSchema.parse(rawInput)
  await platformAdminRequest(`${REPLAY_PROCESS_PATH}/revoke`, {
    method: 'POST', actor,
    body: {
      expected_hotkey: input.expectedHotkey,
      expected_key_sha256: input.expectedKeySha256,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  })
  return fetchReplayProcessReadiness()
}

export async function fetchArtifactReleaseControl() {
  const payload = await platformAdminRequest('/api/v1/admin/artifact-release-settings')
  return artifactReleaseControlSchema.parse(payload)
}

export async function updateArtifactReleaseSettings(actor: string, rawInput: unknown) {
  const input = updateArtifactReleaseSettingsInputSchema.parse(rawInput)
  type ArtifactReleaseRequest = PlatformOperations['create_settings_revision_api_v1_admin_artifact_release_settings_post']['requestBody']['content']['application/json']
  const body = {
    expected_revision: input.expectedRevision,
    disclosure: input.disclosure,
    embargo_hours: input.embargoHours,
    reason: input.reason,
    actor,
    confirmation: input.confirmation,
  } satisfies ArtifactReleaseRequest
  await platformAdminRequest('/api/v1/admin/artifact-release-settings', {
    method: 'POST',
    actor,
    // Every field the platform's request model declares. An omitted one is a
    // field the platform resets to its default, and on this board that means
    // the subnet's release policy changing as a side effect of an unrelated
    // window edit.
    body,
  })
  return fetchArtifactReleaseControl()
}

const SUBMISSION_TERMS_PATH = '/api/v1/public/submission-terms'

/**
 * Every competition's submission terms: deliverable, cooldown and own fee.
 * A Platform that predates the endpoint answers 404; report that plainly
 * (with where the same facts live there) instead of failing the read.
 */
export async function fetchCompetitionSubmissionTerms() {
  try {
    const payload = await platformPublicRequest(SUBMISSION_TERMS_PATH)
    return submissionTermsReadSchema.parse({
      competitions: submissionTermsSchema.parse(payload).competitions,
      note: null,
    })
  } catch (error) {
    if (!isPlatformPublicNotFound(error)) throw error
    return submissionTermsReadSchema.parse({
      competitions: null,
      note:
        'This Platform predates per-competition submission terms: every upload lane '
        + 'charges get_submission_cooldown fee_amount_rao, generator uploads only while '
        + 'get_generator_competition_settings upload_fee_required is true.',
    })
  }
}

const SUBMISSION_SETTINGS_PATH = '/api/v1/admin/submission-settings'

/**
 * Every SN-485 readmission: the paid lane (admitted, or credited when refused
 * after payment) and uploads classified as readmissions, with totals, the
 * active era's free admissions by category, activation and the cost basis.
 */
export async function fetchReadmissions(rawInput: unknown) {
  const input = listReadmissionsInputSchema.parse(rawInput ?? {})
  const params = new URLSearchParams()
  if (input.benchVersion !== undefined) params.set('bench_version', String(input.benchVersion))
  if (input.minerColdkey !== undefined) params.set('miner_coldkey', input.minerColdkey)
  params.set('limit', String(input.limit))
  params.set('offset', String(input.offset))
  const payload = await platformAdminRequest(
    `/api/v1/admin/readmissions?${params.toString()}`,
  )
  return adminReadmissionsSchema.parse(payload)
}

export async function fetchSubmissionSettingsControl() {
  const payload = await platformAdminRequest(SUBMISSION_SETTINGS_PATH)
  return submissionSettingsControlSchema.parse(payload)
}

export async function updateSubmissionSettings(actor: string, rawInput: unknown) {
  const input = updateSubmissionSettingsInputSchema.parse(rawInput)
  const competitionFees =
    input.competitionFees === undefined ? undefined : canonicalCompetitionFees(input.competitionFees)
  await platformAdminRequest(SUBMISSION_SETTINGS_PATH, {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      cooldown_seconds: input.cooldownSeconds,
      fee_amount_rao: input.feeAmountRao,
      // Omitted (not null) when unset, so an older Platform sees exactly the
      // body it always did and the current overrides carry forward.
      ...(competitionFees === undefined ? {} : { competition_fees: competitionFees }),
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  const control = await fetchSubmissionSettingsControl()
  if (competitionFees !== undefined) {
    // A Platform that predates per-competition fees refuses the extended
    // confirmation phrase, but never report a price as set unless the stored
    // revision carries it.
    const stored = JSON.stringify(canonicalCompetitionFees(control.current.competition_fees))
    if (stored !== JSON.stringify(competitionFees)) {
      throw new Error(
        `Platform stored revision ${control.current.revision} with competition_fees ${stored}, `
        + `not ${JSON.stringify(competitionFees)}: it predates per-competition fees or the `
        + 'settings moved. Re-read get_submission_cooldown before writing again.',
      )
    }
  }
  return control
}

const OWNER_COOLDOWNS_PATH = `${SUBMISSION_SETTINGS_PATH}/owner-cooldowns`

export async function fetchOwnerCooldowns(rawInput: unknown) {
  const input = ownerCooldownsInputSchema.parse(rawInput ?? {})
  if ((input.scope === undefined) !== (input.ownerKey === undefined)) {
    throw new Error('scope and ownerKey must be given together')
  }
  const params = new URLSearchParams({
    include_inactive: String(input.includeInactive),
    limit: String(input.limit),
  })
  if (input.scope !== undefined && input.ownerKey !== undefined) {
    params.set('scope', input.scope)
    params.set('owner_key', input.ownerKey)
  }
  const payload = await platformAdminRequest(`${OWNER_COOLDOWNS_PATH}?${params.toString()}`)
  return ownerCooldownsSchema.parse(payload)
}

export async function setOwnerCooldown(actor: string, rawInput: unknown) {
  const input = setOwnerCooldownInputSchema.parse(rawInput)
  const expected = setOwnerCooldownConfirmation(input)
  if (input.confirmation !== expected) {
    throw new Error(`confirmation must be exactly ${expected}`)
  }
  const payload = await platformAdminRequest(OWNER_COOLDOWNS_PATH, {
    method: 'POST',
    actor,
    body: {
      scope: input.scope,
      owner_key: input.ownerKey,
      cooldown_seconds: input.cooldownSeconds,
      expires_in_days: input.expiresInDays,
      expected_revision: input.expectedRevision,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return ownerCooldownLookupSchema.parse(payload)
}

export async function revokeOwnerCooldown(actor: string, rawInput: unknown) {
  const input = revokeOwnerCooldownInputSchema.parse(rawInput)
  const expected = revokeOwnerCooldownConfirmation(input)
  if (input.confirmation !== expected) {
    throw new Error(`confirmation must be exactly ${expected}`)
  }
  const payload = await platformAdminRequest(`${OWNER_COOLDOWNS_PATH}/revoke`, {
    method: 'POST',
    actor,
    body: {
      scope: input.scope,
      owner_key: input.ownerKey,
      expected_revision: input.expectedRevision,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return ownerCooldownLookupSchema.parse(payload)
}

const HOTKEY_BANS_PATH = '/api/v1/admin/hotkey-bans'

export async function fetchHotkeyBans(limit: number, offset: number) {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  })
  const payload = await platformAdminRequest(`${HOTKEY_BANS_PATH}?${query}`)
  return hotkeyBanListSchema.parse(payload)
}

export async function fetchHotkeyBan(rawInput: unknown) {
  const input = hotkeyBanLookupInputSchema.parse(rawInput)
  const query = new URLSearchParams({ history_limit: String(input.historyLimit) })
  const payload = await platformAdminRequest(
    `${HOTKEY_BANS_PATH}/${encodeURIComponent(input.hotkey)}?${query}`,
  )
  return hotkeyBanControlSchema.parse(payload)
}

export async function unbanHotkey(rawInput: unknown, actor: string) {
  const input = unbanHotkeyInputSchema.parse(rawInput)
  type HotkeyUnbanRequest =
    PlatformOperations['remove_hotkey_ban_api_v1_admin_hotkey_bans__hotkey__unban_post']['requestBody']['content']['application/json']
  const body = {
    expected_banned_at: input.expectedBannedAt,
    reason: input.reason,
    confirmation: input.confirmation,
  } satisfies HotkeyUnbanRequest
  const payload = await platformAdminRequest(
    `${HOTKEY_BANS_PATH}/${encodeURIComponent(input.hotkey)}/unban`,
    { method: 'POST', actor, body },
  )
  hotkeyUnbanResponseSchema.parse(payload)
  return fetchHotkeyBan({ hotkey: input.hotkey, historyLimit: 20 })
}

export async function applyScreenerReviewSettings(actor: string, rawInput: unknown) {
  const input = applyScreenerReviewSettingsInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/screener-review-settings', {
    method: 'POST',
    actor,
    body: {
      scope: input.scope,
      expected_revision: input.expectedRevision,
      settings: input.settings,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return screenerReviewRevisionSchema.parse(payload)
}

export async function rotateScreenerPolicyManifest(actor: string, rawInput: unknown) {
  const input = rotateScreenerPolicyManifestInputSchema.parse(rawInput)
  const control = await fetchScreenerReviewControl()
  const current = control.current.find((revision) => revision.scope === input.scope)
  if (!current) {
    throw new Error(`No screener review settings revision exists for scope ${input.scope}; create one before rotating its policy manifest.`)
  }
  await platformAdminRequest('/api/v1/admin/screener-review-settings', {
    method: 'POST',
    actor,
    body: {
      scope: input.scope,
      expected_revision: input.expectedRevision,
      settings: {
        ...current.settings,
        policy_manifest_profile: input.profile,
        policy_manifest_rotation_id: input.rotationId,
      },
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return fetchScreenerPolicyManifestControl()
}

const EFFICIENCY_BONUS_SETTINGS_PATH = '/api/v1/admin/efficiency-bonus-settings'

export async function fetchEfficiencyBonusSettings() {
  const payload = await platformAdminRequest(EFFICIENCY_BONUS_SETTINGS_PATH)
  return efficiencyBonusSettingsControlSchema.parse(payload)
}

// The platform answers a stale `expected_revision`, and a concurrent write that
// wins the same parent revision, with 409 and a message naming the revision now
// current. Name the recovery so an operator re-reads the policy instead of
// retrying a guard that can no longer hold.
function efficiencyBonusConflict(cause: unknown) {
  const message = cause instanceof Error ? cause.message : String(cause)
  if (!/efficiency bonus settings changed/i.test(message)) return null
  return new Error(
    `${message}. Nothing was applied: re-read get_efficiency_bonus_settings and resubmit with the revision it reports.`,
  )
}

export async function setEfficiencyBonusSettings(rawInput: unknown, actor: string) {
  const input = setEfficiencyBonusSettingsInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(EFFICIENCY_BONUS_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    return efficiencyBonusSettingsRevisionSchema.parse(payload)
  } catch (cause) {
    throw efficiencyBonusConflict(cause) ?? cause
  }
}

const EMISSION_ELIGIBILITY_PATH = '/api/v1/admin/emission-eligibility'

/** The terminal-review emission posture, its history, and the rehearsal feed.
 *
 * Read-only on purpose. The gate decides who the validator fold may pay and it
 * ships `off`; moving it is deliberately a Platform write with a typed
 * confirmation, not something this console can do as a side effect of a read.
 */
export async function fetchEmissionEligibility() {
  const payload = await platformAdminRequest(EMISSION_ELIGIBILITY_PATH)
  return emissionEligibilityControlSchema.parse(payload)
}

/** One exact artifact's eligibility record, plus whether the fold can see it. */
export async function fetchAgentEmissionEligibility(rawInput: unknown) {
  const { agentId } = agentEmissionEligibilityInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(agentId)}/emission-eligibility`,
  )
  return agentEmissionEligibilitySchema.parse(payload)
}

const CLEAN_BOARD_SETTINGS_PATH = '/api/v1/admin/clean-board-settings'

export async function fetchCleanBoardSettings() {
  const payload = await platformAdminRequest(CLEAN_BOARD_SETTINGS_PATH)
  return cleanBoardSettingsControlSchema.parse(payload)
}

export async function setCleanBoardSettings(rawInput: unknown, actor: string) {
  const input = setCleanBoardSettingsInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(CLEAN_BOARD_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    cleanBoardSettingsRevisionSchema.parse(payload)
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : String(cause)
    if (/clean board settings changed/i.test(message)) {
      throw new Error(
        `${message}. Nothing was applied: re-read get_clean_board_policy and resubmit with the revision it reports.`,
      )
    }
    throw cause
  }
  return fetchCleanBoardSettings()
}

const GAMMA_ROUTE_PATH = '/api/v1/admin/gamma-route'

export async function fetchGammaRoute(decisionLimit = 5) {
  const payload = await platformAdminRequest(
    `${GAMMA_ROUTE_PATH}?decision_limit=${encodeURIComponent(String(decisionLimit))}`,
  )
  return gammaRouteControlSchema.parse(payload)
}

// The platform stores the whole policy per revision. The MCP write takes a
// partial settings object and fills the rest from the effective policy, so an
// operator flipping mode or emergency_stop cannot silently reset watermarks.
export async function setGammaRouteSettings(rawInput: unknown, actor: string) {
  const input = setGammaRouteSettingsInputSchema.parse(rawInput)
  const current = await fetchGammaRoute(0)
  try {
    const payload = await platformAdminRequest(GAMMA_ROUTE_PATH, {
      method: 'POST',
      actor,
      body: {
        expected_revision: input.expectedRevision,
        settings: { ...current.effective, ...input.settings },
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    gammaRouteSettingsRevisionSchema.parse(payload)
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : String(cause)
    if (/gamma route settings changed/i.test(message)) {
      throw new Error(
        `${message}. Nothing was applied: re-read get_gamma_route and resubmit with the revision it reports.`,
      )
    }
    throw cause
  }
  return fetchGammaRoute()
}

const BURN_SETTINGS_PATH = '/api/v1/admin/burn-settings'

export async function fetchBurnSettings() {
  const payload = await platformAdminRequest(BURN_SETTINGS_PATH)
  return burnSettingsControlSchema.parse(payload)
}

// The platform refuses a burn revision on a stale `expected_revision` or a
// concurrent write that won the same parent, and its message names the revision
// now current. Keep that wording verbatim and only append the recovery — an
// operator reading "nothing was applied" about the emission split must not have
// to wonder whether Backroom paraphrased it.
function burnSettingsConflict(cause: unknown) {
  const message = cause instanceof Error ? cause.message : String(cause)
  if (!/burn settings changed/i.test(message)) return null
  return new Error(
    `${message}. Nothing was applied: re-read get_burn_settings and resubmit with the revision it reports.`,
  )
}

export async function setBurnSettings(rawInput: unknown, actor: string) {
  const input = setBurnSettingsInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(BURN_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    burnSettingsRevisionSchema.parse(payload)
  } catch (cause) {
    throw burnSettingsConflict(cause) ?? cause
  }
  return fetchBurnSettings()
}

const TRACK_SHARE_SETTINGS_PATH = '/api/v1/admin/track-share-settings'

export async function fetchTrackShareSettings() {
  const payload = await platformAdminRequest(TRACK_SHARE_SETTINGS_PATH)
  return trackShareSettingsControlSchema.parse(payload)
}

function trackShareSettingsConflict(cause: unknown) {
  const message = cause instanceof Error ? cause.message : String(cause)
  if (/track share settings changed/i.test(message)) {
    return new Error(
      `${message}. Nothing was applied: re-read get_track_share_settings and resubmit with the revision it reports.`,
    )
  }
  if (/confirmation must be exactly/i.test(message)) {
    return new Error(
      `${message}. Nothing was applied: the confirmation spells out every nonzero share in track order, e.g. "APPLY TRACK SHARES memory=9000 generator=1000", or "CLEAR TRACK SHARES" to unset.`,
    )
  }
  return null
}

export async function setTrackShareSettings(rawInput: unknown, actor: string) {
  const input = setTrackShareSettingsInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(TRACK_SHARE_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    trackShareSettingsRevisionSchema.parse(payload)
  } catch (cause) {
    throw trackShareSettingsConflict(cause) ?? cause
  }
  return fetchTrackShareSettings()
}

const EMISSION_ALLOCATION_PATH = '/api/v1/admin/emission-allocation'

export async function fetchEmissionAllocation() {
  const payload = await platformAdminRequest(EMISSION_ALLOCATION_PATH)
  return emissionAllocationControlSchema.parse(payload)
}

// Platform names the revision now current on a stale write; keep its message
// verbatim and only append the recovery.
function emissionAllocationConflict(cause: unknown) {
  const message = cause instanceof Error ? cause.message : String(cause)
  if (/emission allocation changed/i.test(message)) {
    return new Error(
      `${message}. Nothing was applied: re-read get_emission_allocation and resubmit with the revision it reports.`,
    )
  }
  return null
}

export async function setEmissionAllocation(rawInput: unknown, actor: string) {
  const input = setEmissionAllocationInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(EMISSION_ALLOCATION_PATH, {
      method: 'POST',
      actor,
      body: {
        expected_revision: input.expectedRevision,
        settings: { entries: input.entries },
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
    emissionAllocationRevisionSchema.parse(payload)
  } catch (cause) {
    throw emissionAllocationConflict(cause) ?? cause
  }
  return fetchEmissionAllocation()
}

const CONFIRMATION_BUNDLE_SETTINGS_PATH = '/api/v1/admin/confirmation-bundle-settings'
const CONFIRMATION_BUNDLES_PATH = '/api/v1/admin/confirmation-bundles'

export async function fetchConfirmationBundleSettings() {
  const payload = await platformAdminRequest(CONFIRMATION_BUNDLE_SETTINGS_PATH)
  return confirmationBundleSettingsControlSchema.parse(payload)
}

function confirmationBundleWriteRefusal(cause: unknown, readTool: string) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  return new Error(
    `${cause.message}. Nothing was applied: re-read ${readTool} and resubmit with its current revision or generation.`,
  )
}

export async function setConfirmationBundleSettings(rawInput: unknown, actor: string) {
  const input = setConfirmationBundleSettingsInputSchema.parse(rawInput)
  try {
    await platformAdminRequest(CONFIRMATION_BUNDLE_SETTINGS_PATH, {
      method: 'POST',
      actor,
      // A settings revision is the complete policy, never a patch. In
      // particular, Backroom does not infer or preserve a profile identity the
      // operator did not include in this exact reviewed write.
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
  } catch (cause) {
    throw (
      confirmationBundleWriteRefusal(cause, 'get_confirmation_bundle_settings') ??
      cause
    )
  }
  return fetchConfirmationBundleSettings()
}

export async function fetchConfirmationBundles(rawInput: unknown = {}) {
  const input = confirmationBundleListInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    generation: input.generation,
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.state !== undefined) query.set('state', input.state)
  const payload = await platformAdminRequest(`${CONFIRMATION_BUNDLES_PATH}?${query}`)
  return confirmationBundleListSchema.parse(payload)
}

export async function fetchConfirmationBundle(rawInput: unknown) {
  const input = confirmationBundleDetailInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `${CONFIRMATION_BUNDLES_PATH}/${encodeURIComponent(input.bundleId)}`,
  )
  return confirmationBundleViewSchema.parse(payload)
}

function confirmationLanePage(list: {
  count: number
  items: Array<{
    bundle_id: string
    bench_version: number
    state: string
    created_at: string
    tickets: ConfirmationLanePage['items'][number]['tickets']
  }>
  budget: ConfirmationLanePage['budget']
  shadow_calibration: {
    completed_bundle_count: number
    failed_bundle_count: number
    superseded_bundle_count: number
    bench_version: number
  }
}): ConfirmationLanePage {
  return {
    count: list.count,
    items: list.items.map((bundle) => ({
      bundle_id: bundle.bundle_id,
      bench_version: bundle.bench_version,
      state: bundle.state,
      created_at: bundle.created_at,
      tickets: bundle.tickets,
    })),
    budget: list.budget,
    shadow_calibration: {
      completed_bundle_count: list.shadow_calibration.completed_bundle_count,
      failed_bundle_count: list.shadow_calibration.failed_bundle_count,
      superseded_bundle_count: list.shadow_calibration.superseded_bundle_count,
      bench_version: list.shadow_calibration.bench_version,
    },
  }
}

export async function fetchConfirmationLaneDiagnosis(rawInput: unknown = {}) {
  const input = confirmationBundleListInputSchema.parse(rawInput)
  const [settings, fleet, ...lists] = await Promise.all([
    fetchConfirmationBundleSettings(),
    fetchValidatorFleet(),
    ...CONFIRMATION_LANE_STATES.map((state) =>
      fetchConfirmationBundles({
        generation: input.generation,
        state,
        limit: 100,
        offset: 0,
      }),
    ),
  ])
  const pages = Object.fromEntries(
    CONFIRMATION_LANE_STATES.map((state, index) => [
      state,
      confirmationLanePage(lists[index]!),
    ]),
  ) as Record<(typeof CONFIRMATION_LANE_STATES)[number], ConfirmationLanePage>
  return {
    ...diagnoseConfirmationLane({
      observedAt: new Date().toISOString(),
      mode: settings.effective.settings.mode,
      issuanceActive: settings.effective.issuance_active,
      settingsRevision: settings.effective.revision,
      dailyBundleCap: settings.effective.settings.daily_bundle_cap,
      dailyDollarCapMicrousd: settings.effective.settings.daily_dollar_cap_microusd,
      profileRevision: settings.effective.settings.profile_revision,
      profileInstalled: settings.effective.profile_installed,
      installedProfiles: settings.effective.installed_profiles,
      fleet,
      pages,
    }),
    generation: input.generation,
    active_bench_version: lists[0]!.active_bench_version,
  }
}

export async function authorizeConfirmationBundleRetest(
  rawInput: unknown,
  actor: string,
) {
  const input = authorizeConfirmationBundleRetestInputSchema.parse(rawInput)
  try {
    const payload = await platformAdminRequest(
      `${CONFIRMATION_BUNDLES_PATH}/${encodeURIComponent(input.bundleId)}/authorize-retest`,
      {
        method: 'POST',
        actor,
        body: {
          request_id: input.requestId,
          expected_generation: input.expectedGeneration,
          reason: input.reason,
          actor,
          confirmation: input.confirmation,
        },
      },
    )
    return confirmationBundleRetestResponseSchema.parse(payload)
  } catch (cause) {
    throw (
      confirmationBundleWriteRefusal(cause, 'get_confirmation_bundle') ?? cause
    )
  }
}

const CONTINUAL_RETEST_SETTINGS_PATH = '/api/v1/admin/continual-retest-settings'

export async function fetchContinualRetestSettings() {
  const payload = await platformAdminRequest(CONTINUAL_RETEST_SETTINGS_PATH)
  return parseContinualRetestSettingsControl(payload)
}

export async function setContinualRetestSettings(rawInput: unknown, actor: string) {
  const input = setContinualRetestSettingsInputSchema.parse(rawInput)
  // Read the contract before writing to it. Backroom and the platform deploy
  // separately, so this page can be running against a build that has no cohort
  // size; the platform forbids unknown fields, and a rejected revision takes
  // the aggregate mode, the idle switch, and the stand-down policy down with
  // it. `expected_revision` still guards the write, so reading first races
  // nothing.
  const current = await fetchContinualRetestSettings()
  await platformAdminRequest(CONTINUAL_RETEST_SETTINGS_PATH, {
    method: 'POST',
    actor,
    body: {
      scope: input.scope,
      expected_revision: input.expectedRevision,
      settings: continualRetestSettingsForPlatform(input.settings, current),
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return fetchContinualRetestSettings()
}

const QUEUE_POLICY_SETTINGS_PATH = '/api/v1/admin/queue-policy-settings'

export async function fetchQueuePolicySettings() {
  const payload = await platformAdminRequest(QUEUE_POLICY_SETTINGS_PATH)
  return queuePolicySettingsControlSchema.parse(payload)
}

// The platform refuses a queue policy revision two ways, and it owns the wording
// of both: a stale `expected_revision` (or a concurrent write that won the same
// parent) and a live lane change attempted while a benchmark rollout is open.
// Keep its detail text verbatim and only append the recovery, so an operator
// never reads a Backroom paraphrase of a refusal the platform decided.
function queuePolicyRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const recovery = /rollout/i.test(cause.message)
    ? 'Nothing was applied: the lane cycle stays locked while a benchmark rollout is open — read effective.rollout_locked_fields from get_queue_policy_settings. Next-rollout cohort sizes can still be changed, and they only take effect at the next rollout start.'
    : 'Nothing was applied: re-read get_queue_policy_settings and resubmit with the revision it reports.'
  return new Error(`${cause.message}. ${recovery}`)
}

// A platform released before the deferred_source_review retirement still
// requires that block on every write and still returns it on read, while this
// Backroom no longer models it. Release deploys Platform and Backroom in
// parallel, so for that window carry the live block over unchanged instead of
// failing every write. Delete once every platform runs the retirement.
//
// Only Platform's request-validation refusal qualifies. That platform answers
// a body missing the block with the generic validation envelope (422,
// error_code 3001, "request validation failed"): field names stay in its logs,
// so the detail cannot name the block. Validation depends on the body alone,
// never on live state, so the retry, whose body differs only by the block,
// can succeed only when the block was what failed; a route refusal such as a
// wrong scope carries its own code and is never retried. The platform's own
// GET then decides: a retired platform no longer returns the block, so this
// returns null and the original refusal stands.
const PLATFORM_REQUEST_VALIDATION_ERROR_CODE = 3001
const legacyDeferredSourceReviewSchema = z.object({
  effective: z.object({
    settings: z.object({
      deferred_source_review: z.record(z.string(), z.unknown()),
    }),
  }),
})

async function legacyDeferredSourceReviewBlock(cause: unknown) {
  if (
    !(cause instanceof PlatformAdminError) ||
    cause.status !== 422 ||
    cause.errorCode !== PLATFORM_REQUEST_VALIDATION_ERROR_CODE
  ) {
    return null
  }
  let payload: unknown
  try {
    payload = await platformAdminRequest(QUEUE_POLICY_SETTINGS_PATH)
  } catch {
    return null
  }
  const legacy = legacyDeferredSourceReviewSchema.safeParse(payload)
  return legacy.success ? legacy.data.effective.settings.deferred_source_review : null
}

export async function setQueuePolicySettings(rawInput: unknown, actor: string) {
  const input = setQueuePolicySettingsInputSchema.parse(rawInput)
  const post = (settings: Record<string, unknown>) =>
    platformAdminRequest(QUEUE_POLICY_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
  try {
    try {
      await post(input.settings)
    } catch (cause) {
      const legacyBlock = await legacyDeferredSourceReviewBlock(cause)
      if (legacyBlock === null) throw cause
      // Nothing was stored by the 422, and expected_revision still guards
      // the retry against a concurrent write.
      await post({ ...input.settings, deferred_source_review: legacyBlock })
    }
  } catch (cause) {
    throw queuePolicyRefusal(cause) ?? cause
  }
  return fetchQueuePolicySettings()
}

const SCREENER_POLICY_ACTIVATION_PATH = '/api/v1/admin/screener-policy-activation'
const V13_REVIEW_CLOCK_PATH = `${SCREENER_POLICY_ACTIVATION_PATH}/review-clock`

export async function fetchV13ReviewClock() {
  return v13ReviewClockScheduleSchema.parse(await platformAdminRequest(V13_REVIEW_CLOCK_PATH))
}

export async function fetchScreenerPolicyActivation() {
  const payload = await platformAdminRequest(SCREENER_POLICY_ACTIVATION_PATH)
  return screenerPolicyActivationViewSchema.parse(payload)
}

export async function fetchScoredPolicyRescreen() {
  const payload = await platformAdminRequest(`${SCREENER_POLICY_ACTIVATION_PATH}/scored-rescreen`)
  return scoredPolicyRescreenViewSchema.parse(payload)
}

export async function restoreScoredScreeningSnapshot(rawInput: unknown, actor: string) {
  const input = restoreScoredScreeningSnapshotInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `${SCREENER_POLICY_ACTIVATION_PATH}/restore-scored-snapshot`,
    {
      method: 'POST',
      actor,
      body: {
        expected_current_activation_revision: input.expectedCurrentActivationRevision,
        source_activation_revision: input.sourceActivationRevision,
        source_policy_version: input.sourcePolicyVersion,
        target_policy_version: input.targetPolicyVersion,
        bench_version: input.benchVersion,
        expected_count: input.expectedCount,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    },
  )
  return restoreScoredScreeningSnapshotResponseSchema.parse(payload)
}

const INFERENCE_CONCURRENCY_SETTINGS_PATH = '/api/v1/admin/inference-concurrency-settings'
const INFERENCE_RUNTIME_METRICS_PATH = '/api/v1/admin/inference-runtime-metrics'
const INFERENCE_FAILURE_TAXONOMY_PATH = '/api/v1/admin/inference-failure-taxonomy'
const INFERENCE_TRACES_PATH = '/api/v1/admin/traces'
const RUNTIME_PROFILES_PATH = '/api/v1/admin/runtime-profiles'

export async function fetchInferenceRuntimeMetrics() {
  const payload = await platformAdminRequest(INFERENCE_RUNTIME_METRICS_PATH, {
    timeoutMs: 30_000,
  })
  return inferenceRuntimeMetricsSchema.parse(payload)
}

export async function fetchInferenceGrantCosts(hours: number) {
  const window = z.number().int().min(1).max(744).parse(hours)
  return inferenceGrantCostsSchema.parse(await platformAdminRequest(
    `/api/v1/admin/inference-grant-costs?hours=${window}`,
    { timeoutMs: 30_000 },
  ))
}

export async function fetchInferenceLedgerCostDistribution(hours: number) {
  const window = z.number().int().min(1).max(744).parse(hours)
  return inferenceLedgerCostDistributionSchema.parse(await platformAdminRequest(
    `/api/v1/admin/inference-ledger-cost-distribution?hours=${window}`,
    { timeoutMs: 30_000 },
  ))
}

const SOURCE_REVIEW_QUEUE_SLO_PATH = '/api/v1/admin/source-review-queue-slo'

export async function fetchSourceReviewQueueSlo() {
  const payload = await platformAdminRequest(SOURCE_REVIEW_QUEUE_SLO_PATH)
  return sourceReviewQueueSloSchema.parse(payload)
}

const ATH_REVIEW_QUEUE_SLO_PATH = '/api/v1/admin/ath-review-queue-slo'

export async function fetchAthReviewQueueSlo() {
  const payload = await platformAdminRequest(ATH_REVIEW_QUEUE_SLO_PATH)
  return athReviewQueueSloSchema.parse(payload)
}

export async function fetchOutlierEscalation(rawInput: unknown = {}) {
  const input = outlierEscalationInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    window_hours: String(input.windowHours),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/outlier-escalation?${params.toString()}`,
    { retries: 1 },
  )
  return outlierEscalationSchema.parse(payload)
}

export async function getTransformAudit(rawInput: unknown = {}) {
  const input = transformAuditInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    failed_only: String(input.failedOnly),
  })
  if (input.benchVersion !== undefined) {
    params.set('bench_version', String(input.benchVersion))
  }
  const payload = await platformAdminRequest(
    `/api/v1/admin/transform-audit?${params.toString()}`,
    { retries: 1 },
  )
  return transformAuditSchema.parse(payload)
}

export async function fetchClaimProvenanceCases(rawInput: unknown) {
  const input = claimProvenanceCasesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    artifact_sha256: input.artifactSha256,
    run_id: input.runId,
    include_unflagged: String(input.includeUnflagged),
    limit: String(input.limit),
  })
  if (input.caseId) params.set('case_id', input.caseId)
  if (input.finding) params.set('finding', input.finding)
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(input.agentId)}/claim-provenance?${params.toString()}`,
    { retries: 1 },
  )
  return claimProvenanceCasesSchema.parse(payload)
}

export async function fetchOutlierEscalationDryRun(rawInput: unknown = {}) {
  const input = outlierEscalationDryRunInputSchema.parse(rawInput)
  const params = new URLSearchParams({ limit: String(input.limit) })
  if (input.benchVersion !== undefined) {
    params.set('bench_version', String(input.benchVersion))
  }
  if (input.minCohortSize !== undefined) {
    params.set('min_cohort_size', String(input.minCohortSize))
  }
  if (input.modifiedZThreshold !== undefined) {
    params.set('modified_z_threshold', String(input.modifiedZThreshold))
  }
  if (input.minCompositeFloor !== undefined) {
    params.set('min_composite_floor', String(input.minCompositeFloor))
  }
  if (input.perAxisEnforce !== undefined) {
    params.set('per_axis_enforce', String(input.perAxisEnforce))
  }
  const payload = await platformAdminRequest(
    `/api/v1/admin/outlier-escalation/dry-run?${params.toString()}`,
    { retries: 1 },
  )
  return outlierEscalationDryRunSchema.parse(payload)
}

export async function fetchQuorumIntegrity(rawInput: unknown = {}) {
  const input = quorumIntegrityInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    min_spread: String(input.minSpread),
    tight_pair_gap: String(input.tightPairGap),
    min_shared_quorums: String(input.minSharedQuorums),
    limit: String(input.limit),
  })
  if (input.benchVersion !== undefined) {
    params.set('bench_version', String(input.benchVersion))
  }
  const payload = await platformAdminRequest(
    `/api/v1/admin/quorum-integrity?${params.toString()}`,
    { retries: 1 },
  )
  return quorumIntegritySchema.parse(payload)
}

export async function fetchTranscriptMirrorSettings() {
  const payload = await platformAdminRequest(
    '/api/v1/admin/transcript-mirror-settings',
    { retries: 1 },
  )
  return transcriptMirrorSettingsSchema.parse(payload)
}

export async function fetchInferenceFailureTaxonomy() {
  const payload = await platformAdminRequest(INFERENCE_FAILURE_TAXONOMY_PATH, {
    timeoutMs: 30_000,
  })
  return inferenceFailureTaxonomySchema.parse(payload)
}

export async function fetchInferenceTraceObjects(rawInput: unknown) {
  const input = listInferenceTracesInputSchema.parse(rawInput)
  const query = new URLSearchParams()
  query.set('scope', input.scope)
  if (input.lane) query.set('lane', input.lane)
  if (input.kind) query.set('kind', input.kind)
  if (input.dt) query.set('dt', input.dt)
  if (input.hour) query.set('hour', input.hour)
  if (input.prefix) query.set('prefix', input.prefix)
  query.set('max_keys', String(input.maxKeys))
  if (input.continuationToken) {
    query.set('continuation_token', input.continuationToken)
  }
  const payload = await platformAdminRequest(
    `${INFERENCE_TRACES_PATH}?${query.toString()}`,
    { timeoutMs: 30_000, retries: 1 },
  )
  return traceObjectListSchema.parse(payload)
}

export async function createInferenceTraceDownloadUrl(
  rawInput: unknown,
  actor: string,
) {
  const input = traceDownloadUrlInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(`${INFERENCE_TRACES_PATH}/download-url`, {
    method: 'POST',
    actor,
    timeoutMs: 30_000,
    body: { key: input.key, expires_in: input.expiresInSeconds },
  })
  return traceDownloadUrlSchema.parse(payload)
}

export async function peekInferenceTrace(rawInput: unknown, actor: string) {
  const input = peekInferenceTraceInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(`${INFERENCE_TRACES_PATH}/peek`, {
    method: 'POST',
    actor,
    // The platform downloads and decodes the object server-side first.
    timeoutMs: 60_000,
    body: {
      key: input.key,
      max_records: input.maxRecords,
      offset_records: input.offsetRecords,
      include_bodies: input.includeBodies,
    },
  })
  return tracePeekResponseSchema.parse(payload)
}

export async function captureRuntimeProfile(rawInput: unknown, actor: string) {
  const input = runtimeProfileCaptureInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(RUNTIME_PROFILES_PATH, {
    method: 'POST',
    actor,
    timeoutMs: (input.seconds ?? 0) * 1_000 + 15_000,
    body: {
      target: input.target,
      profile_type: input.profileType,
      seconds: input.seconds,
      reason: input.reason,
      confirmation: input.confirmation,
    },
  })
  return runtimeProfileArtifactSchema.parse(payload)
}

export async function fetchRuntimeProfile(rawInput: unknown) {
  const input = runtimeProfileLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `${RUNTIME_PROFILES_PATH}/${encodeURIComponent(input.profileId)}`,
  )
  return runtimeProfileArtifactSchema.parse(payload)
}

function bytesToBase64(bytes: Uint8Array) {
  let binary = ''
  const chunkSize = 32_768
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize))
  }
  return btoa(binary)
}

async function sha256Hex(bytes: Uint8Array) {
  const copy = new Uint8Array(bytes.byteLength)
  copy.set(bytes)
  const digest = await crypto.subtle.digest('SHA-256', copy.buffer)
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('')
}

export async function downloadRuntimeProfile(rawInput: unknown, actor: string) {
  const input = runtimeProfileLookupInputSchema.parse(rawInput)
  const profile = await fetchRuntimeProfile(input)
  const artifact = await platformAdminBinaryRequest(
    `${RUNTIME_PROFILES_PATH}/${encodeURIComponent(input.profileId)}/download`,
    { actor, maxBytes: 4 * 1024 * 1024 },
  )
  if (artifact.sha256 && artifact.sha256 !== profile.sha256) {
    throw new Error('Runtime profile download checksum disagrees with its metadata')
  }
  if ((await sha256Hex(artifact.bytes)) !== profile.sha256) {
    throw new Error('Runtime profile bytes do not match the recorded checksum')
  }
  return runtimeProfileDownloadSchema.parse({
    profile,
    encoding: 'base64',
    data_base64: bytesToBase64(artifact.bytes),
  })
}

export async function fetchDecisionLane() {
  const payload = await platformAdminRequest(`${INFERENCE_CONCURRENCY_SETTINGS_PATH}/decision-lane`)
  return decisionLaneStatusSchema.parse(payload)
}

export async function fetchInferenceConcurrencySettings() {
  const payload = await platformAdminRequest(INFERENCE_CONCURRENCY_SETTINGS_PATH)
  return inferenceConcurrencySettingsControlSchema.parse(payload)
}

// The platform refuses a revision on a stale `expected_revision`, on a
// concurrent write that won the same parent, and on a scope other than '*'. It
// owns the wording of all three; keep the detail verbatim and append only the
// recovery.
function inferenceConcurrencyRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  return new Error(
    `${cause.message}. Nothing was applied: re-read get_inference_concurrency_settings and resubmit with the revision it reports.`,
  )
}

export async function setInferenceConcurrencySettings(rawInput: unknown, actor: string) {
  const input = setInferenceConcurrencySettingsInputSchema.parse(rawInput)
  try {
    await platformAdminRequest(INFERENCE_CONCURRENCY_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
  } catch (cause) {
    throw inferenceConcurrencyRefusal(cause) ?? cause
  }
  return fetchInferenceConcurrencySettings()
}

const VALIDATOR_SLOT_SETTINGS_PATH = '/api/v1/admin/validator-slot-settings'

const V13_SCORER_COHORT_PATH = '/api/v1/admin/v13-scorer-cohort'

export async function fetchV13ScorerCohort() {
  return platformAdminRequest(V13_SCORER_COHORT_PATH)
}

export async function fetchV13ScorerCohortPreflight() {
  return platformAdminRequest(`${V13_SCORER_COHORT_PATH}/preflight`)
}

export async function fetchV13ScorerCohortHistory() {
  return platformAdminRequest(`${V13_SCORER_COHORT_PATH}/history`)
}

export async function fetchV13ReportOnlyCurrentPacket() {
  return platformAdminRequest(`${V13_SCORER_COHORT_PATH}/report-only-current-packet`)
}

export async function activateV13ScorerCohort(input: {
  hotkeys: string[]
  packet: {
    source_revision: string
    release_descriptor_digest: string
    scorer_image_digest: string
    scorer_env_sha256: string
    injected_keys: string[]
  }
  expectedSlotSettingsRevision: number
  expectedSlotSettingsChecksum: string
  reason: string
  confirmation: string
}, actor: string) {
  return platformAdminRequest(V13_SCORER_COHORT_PATH, {
    method: 'POST', actor,
    body: {
      hotkeys: input.hotkeys,
      packet: input.packet,
      expected_slot_settings_revision: input.expectedSlotSettingsRevision,
      expected_slot_settings_checksum: input.expectedSlotSettingsChecksum,
      reason: input.reason,
      confirmation: input.confirmation,
      actor,
    },
  })
}

export async function rotateV13ScorerCohort(input: {
  hotkeys: string[]
  packet: {
    source_revision: string
    release_descriptor_digest: string
    scorer_image_digest: string
    scorer_env_sha256: string
    injected_keys: string[]
  }
  expectedCurrentPacket: {
    source_revision: string
    release_descriptor_digest: string
    scorer_image_digest: string
    scorer_env_sha256: string
    injected_keys: string[]
  }
  expectedCurrentRotationId?: number
  expectedCurrentHotkeys?: string[]
  expectedSlotSettingsRevision: number
  expectedSlotSettingsChecksum: string
  reason: string
  confirmation: string
}, actor: string) {
  return platformAdminRequest(`${V13_SCORER_COHORT_PATH}/rotate`, {
    method: 'POST', actor,
    body: {
      hotkeys: input.hotkeys,
      packet: input.packet,
      expected_current_packet: input.expectedCurrentPacket,
      expected_current_rotation_id: input.expectedCurrentRotationId ?? null,
      expected_current_hotkeys: input.expectedCurrentHotkeys ?? null,
      expected_slot_settings_revision: input.expectedSlotSettingsRevision,
      expected_slot_settings_checksum: input.expectedSlotSettingsChecksum,
      reason: input.reason,
      confirmation: input.confirmation,
      actor,
    },
  })
}

export async function fetchValidatorSlotSettings() {
  const payload = await platformAdminRequest(VALIDATOR_SLOT_SETTINGS_PATH)
  return validatorSlotSettingsControlSchema.parse(payload)
}

// The platform refuses a slot revision three ways and owns the wording of all
// three: a stale `expected_revision` (or a concurrent write that won the same
// parent), a confirmation that does not name the resulting cap, and a scope
// other than the subnet-global `*`. Keep its detail text verbatim and only
// append the recovery, so an operator never reads a Backroom paraphrase of a
// refusal the platform decided.
function validatorSlotRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const recovery = /confirmation/i.test(cause.message)
    ? 'Nothing was applied: the confirmation must name the cap this revision applies, typed out rather than derived from the number above it.'
    : 'Nothing was applied: re-read the current policy (Refresh policy, or get_validator_slot_settings) and resubmit with the revision it reports.'
  return new Error(`${cause.message}. ${recovery}`)
}

export async function setValidatorSlotSettings(rawInput: unknown, actor: string) {
  const input = setValidatorSlotSettingsInputSchema.parse(rawInput)
  try {
    await platformAdminRequest(VALIDATOR_SLOT_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
  } catch (cause) {
    throw validatorSlotRefusal(cause) ?? cause
  }
  // Re-read rather than returning the POST's revision row: the operator wants
  // the `effective` block, which is where hard_slot_ceiling, disk_restricted_slots
  // and the TTL live, and which is what the dispatch path will resolve.
  return fetchValidatorSlotSettings()
}

/** Pause or resume exactly one validator while preserving the complete policy.
 *
 * This intentionally re-reads the authority immediately before writing. The
 * caller's revision is still required and compared locally before Platform's
 * own optimistic-concurrency check, so a stale screen cannot overwrite a
 * newer pause, capacity edit, or resource threshold.
 */
export async function setValidatorIssuancePause(rawInput: unknown, actor: string) {
  const input = setValidatorIssuancePauseInputSchema.parse(rawInput)
  const current = await fetchValidatorSlotSettings()
  if (current.effective.revision !== input.expectedRevision) {
    throw new Error(
      `Validator slot settings changed; refresh before applying (expected ${input.expectedRevision}, current ${current.effective.revision}). Nothing was applied.`,
    )
  }
  const paused = new Set(current.effective.settings.paused_validator_hotkeys)
  if (input.paused) paused.add(input.validatorHotkey)
  else paused.delete(input.validatorHotkey)
  const nextHotkeys = [...paused].sort()
  const alreadyApplied =
    nextHotkeys.length === current.effective.settings.paused_validator_hotkeys.length &&
    nextHotkeys.every(
      (hotkey, index) => hotkey === current.effective.settings.paused_validator_hotkeys[index],
    )
  if (alreadyApplied) return current
  try {
    await platformAdminRequest(VALIDATOR_SLOT_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: VALIDATOR_SLOT_SETTINGS_SCOPE,
        expected_revision: input.expectedRevision,
        settings: {
          ...current.effective.settings,
          paused_validator_hotkeys: nextHotkeys,
        },
        reason: input.reason,
        actor,
        confirmation: validatorIssuanceConfirmation(input.validatorHotkey, input.paused),
      },
    })
  } catch (cause) {
    throw validatorSlotRefusal(cause) ?? cause
  }
  return fetchValidatorSlotSettings()
}

const SCORING_LEASE_SETTINGS_PATH = '/api/v1/admin/scoring-lease-settings'

export async function fetchScoringLeaseSettings() {
  const payload = await platformAdminRequest(SCORING_LEASE_SETTINGS_PATH)
  return scoringLeaseSettingsControlSchema.parse(payload)
}

// The platform owns the wording of every refusal: a stale `expected_revision`,
// a concurrent write, a confirmation that does not name the resulting TTL, an
// out-of-range TTL, or a blank audit field. Keep its text verbatim and append
// the recovery for THAT refusal. Re-reading the revision only fixes a stale or
// concurrent write; advising it for an input refusal sends the operator back
// to repeat the same failing request.
function scoringLeaseRefusal(cause: unknown) {
  if (!(cause instanceof PlatformAdminError)) return null
  if (cause.status !== 409 && cause.status !== 422) return null
  const recovery = /confirmation/i.test(cause.message)
    ? 'Nothing was applied: the confirmation must name the TTL this revision applies, typed out as "APPLY SCORING TICKET TTL <n> MINUTES" rather than derived from the number above it.'
    : cause.status === 422
      ? 'Nothing was applied and the revision did not change: correct the refused input (a whole-minute scoring_ticket_ttl_minutes inside the bounds get_scoring_lease_settings reports, and a reason of at least 8 non-blank characters) and resubmit with the same expectedRevision.'
      : 'Nothing was applied: re-read get_scoring_lease_settings and resubmit with the revision it reports.'
  return new Error(`${cause.message}. ${recovery}`)
}

/** Append one scoring lease revision. It applies to NEW leases only. */
export async function setScoringLeaseSettings(rawInput: unknown, actor: string) {
  const input = setScoringLeaseSettingsInputSchema.parse(rawInput)
  try {
    await platformAdminRequest(SCORING_LEASE_SETTINGS_PATH, {
      method: 'POST',
      actor,
      body: {
        scope: input.scope,
        expected_revision: input.expectedRevision,
        settings: input.settings,
        reason: input.reason,
        actor,
        confirmation: input.confirmation,
      },
    })
  } catch (cause) {
    throw scoringLeaseRefusal(cause) ?? cause
  }
  return fetchScoringLeaseSettings()
}

// The platform's existing public heartbeat view. It is the only place the two
// numbers a cap decision needs — advertised slots and reported disk headroom —
// are already published, so the console reads it rather than asking the platform
// for a new admin endpoint.
const VALIDATOR_FLEET_PATH = '/api/v1/public/validators'

// Advisory context, so failure is not an error. A stale or unreachable fleet
// read must never take down the page that carries the slot kill switch: the
// caller renders a blank fleet block and the cap controls stay usable.
export async function fetchValidatorFleet() {
  try {
    const payload = await platformAdminRequest(VALIDATOR_FLEET_PATH, {
      timeoutMs: 8_000,
      retries: 1,
    })
    return validatorFleetSchema.parse(payload)
  } catch {
    return null
  }
}

// Same public heartbeat view as fetchValidatorFleet, but identity fields stay
// and a failed read is an error. The slot-cap page swallows this because a
// blank fleet block must not take down the kill switch; an MCP diagnosis that
// cannot see versions cannot claim the fleet is current.
export async function fetchValidatorFleetObservability() {
  const payload = await platformAdminRequest(VALIDATOR_FLEET_PATH, {
    timeoutMs: 8_000,
    retries: 1,
  })
  return validatorFleetObservabilitySchema.parse(payload)
}

const VALIDATOR_CAPACITY_PATH = '/api/v1/admin/validator-capacity'

export async function fetchValidatorCapacity() {
  const payload = await platformAdminRequest(VALIDATOR_CAPACITY_PATH, {
    timeoutMs: 15_000,
    retries: 1,
  })
  return validatorCapacitySummarySchema.parse(payload)
}

const VALIDATOR_REQUEST_OUTCOMES_PATH = '/api/v1/admin/validator-request-outcomes'

export async function fetchValidatorRequestOutcomes(validatorHotkey?: string) {
  const query = validatorHotkey
    ? `?validator_hotkey=${encodeURIComponent(validatorHotkey)}`
    : ''
  const payload = await platformAdminRequest(`${VALIDATOR_REQUEST_OUTCOMES_PATH}${query}`, {
    timeoutMs: 8_000,
    retries: 1,
  })
  return validatorRequestOutcomeSummarySchema.parse(payload)
}

const API_SATURATION_PATH = '/api/v1/admin/api-saturation'

// Session-free on Platform, so a short timeout is honest: if this read stalls,
// the API's event loop itself is stalled, not just its database pool.
export async function fetchApiSaturation() {
  const payload = await platformAdminRequest(API_SATURATION_PATH, {
    timeoutMs: 8_000,
    retries: 1,
  })
  return apiSaturationSchema.parse(payload)
}

const HARNESS_MEMORY_PATH = '/api/v1/admin/harness-memory'

function harnessMemoryLimit(limit: number) {
  return Math.min(200, Math.max(1, Math.trunc(limit)))
}

// SN-500 step 1: operator-only harness memory per agent version. Never
// miner-facing; agents with no row were not measured, not light.
export async function fetchHarnessMemoryList(limit = 50, offset = 0) {
  const start = Math.min(100_000, Math.max(0, Math.trunc(offset)))
  const payload = await platformAdminRequest(
    `${HARNESS_MEMORY_PATH}?limit=${harnessMemoryLimit(limit)}&offset=${start}`,
    { timeoutMs: 15_000, retries: 1 },
  )
  return harnessMemoryListSchema.parse(payload)
}

export async function fetchAgentHarnessMemory(agentId: string, limit = 50) {
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(agentId)}/harness-memory?limit=${harnessMemoryLimit(limit)}`,
    { timeoutMs: 15_000, retries: 1 },
  )
  return agentHarnessMemorySchema.parse(payload)
}

export async function fetchLedgerEpochSnapshots(limit = 24) {
  const bounded = Math.min(100, Math.max(1, Math.trunc(limit)))
  const payload = await platformAdminRequest(`/api/v1/public/ledger-epochs?limit=${bounded}`, {
    timeoutMs: 15_000,
    retries: 1,
  })
  return ledgerEpochSnapshotsSchema.parse(payload)
}

export async function fetchValidatorWeightDiagnostics(rawInput: unknown) {
  const input = validatorWeightDiagnosticsInputSchema.parse(rawInput)
  const suffix = input.validatorUid === undefined ? '' : `?validator_uid=${input.validatorUid}`
  const payload = await platformAdminRequest(`/api/v1/admin/validator-weight-diagnostics${suffix}`, {
    timeoutMs: 60_000,
    retries: 0,
  })
  return validatorWeightDiagnosticsSchema.parse(payload) satisfies PlatformOperations['validator_weight_diagnostics_api_v1_admin_validator_weight_diagnostics_get']['responses'][200]['content']['application/json']
}

export async function fetchScreeningQuarantines(
  status: 'active' | 'resolved' | 'all',
  limit = 200,
  offset = 0,
  sort: 'oldest' | 'newest' = 'oldest',
) {
  const query = new URLSearchParams({
    status,
    sort,
    limit: String(limit),
    offset: String(offset),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-quarantines?${query.toString()}`,
  )
  return screeningQuarantineListSchema.parse(payload)
}

export async function fetchScreeningReviewEvents(
  agentId: string | undefined,
  limit = 50,
  offset = 0,
) {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) })
  if (agentId) query.set('agent_id', agentId)
  return screeningReviewEventListSchema.parse(
    await platformAdminRequest(`/api/v1/admin/screening-review-events?${query.toString()}`),
  )
}

export async function resolveScreeningQuarantine(
  rawInput: unknown,
  actor: string,
) {
  const input = resolveScreeningQuarantineInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-quarantines/${encodeURIComponent(input.quarantineId)}/resolve`,
    {
      method: 'POST',
      actor,
      body: { resolution: input.resolution, reason: input.reason },
    },
  )
  return resolveScreeningQuarantineResponseSchema.parse(payload)
}

export async function releaseVerifiedV13CourtClear(rawInput: unknown, actor: string) {
  const input = releaseVerifiedV13CourtClearInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-quarantines/${encodeURIComponent(input.quarantineId)}/release-verified-v13-clear`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        confirmation: input.confirmation,
      },
    },
  )
  return releaseVerifiedV13CourtClearResponseSchema.parse(payload)
}

function toPlatformBatchDecision(decision: {
  quarantineId: string
  expectedAgentId: string
  expectedArtifactSha256: string
  expectedAttemptId?: string
  expectedScoreCount?: number
  resolution: 'release' | 'rescreen' | 'reject'
  reason: string
}) {
  return {
    quarantine_id: decision.quarantineId,
    expected_agent_id: decision.expectedAgentId,
    expected_artifact_sha256: decision.expectedArtifactSha256,
    expected_attempt_id: decision.expectedAttemptId,
    expected_score_count: decision.expectedScoreCount,
    resolution: decision.resolution,
    reason: decision.reason,
  }
}

export async function fetchScreeningQuarantineContexts(rawInput: unknown) {
  const input = screeningQuarantineBatchContextInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    '/api/v1/admin/screening-quarantines/batch-context',
    {
      method: 'POST',
      body: { quarantine_ids: input.quarantineIds },
    },
  )
  return screeningQuarantineBatchContextResponseSchema.parse(payload)
}

export async function previewScreeningQuarantineBatch(rawInput: unknown, actor: string) {
  const input = screeningQuarantineBatchPreviewInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    '/api/v1/admin/screening-quarantines/batch-preview',
    {
      method: 'POST',
      actor,
      body: { decisions: input.decisions.map(toPlatformBatchDecision) },
    },
  )
  return screeningQuarantineBatchPreviewResponseSchema.parse(payload)
}

// Platform applies a batch one decision at a time and prepares a release
// dataset for each release, so a batch of up to 50 can outlast the generic
// 20 s deadline while it keeps committing (#3042).
const QUARANTINE_BATCH_TIMEOUT_MS = 60_000
// A proxy can answer these after the batch reached Platform, while Platform is
// still committing (502 bad gateway, 504 and Cloudflare 524 timeouts).
const GATEWAY_LOST_ANSWER = new Set([502, 504, 524])

export async function executeScreeningQuarantineBatch(rawInput: unknown, actor: string) {
  const input = screeningQuarantineBatchExecuteInputSchema.parse(rawInput)
  const decisions = input.decisions.map(toPlatformBatchDecision)
  let payload: unknown
  try {
    payload = await platformAdminRequest(
      '/api/v1/admin/screening-quarantines/batch-resolve',
      {
        method: 'POST',
        actor,
        body: {
          decisions,
          preview_token: input.previewToken,
          confirmed: input.confirmed,
        },
        timeoutMs: QUARANTINE_BATCH_TIMEOUT_MS,
      },
    )
  } catch (error) {
    // Only a lost answer is uncertain: the batch may have reached Platform and
    // committed some or all of its decisions. A read-back is read-only, so a
    // gateway answer that came before Platform saw the batch costs nothing.
    if (
      !(error instanceof PlatformAdminError) ||
      !(
        error.failure === 'timeout' ||
        error.failure === 'transport' ||
        (error.status !== null && GATEWAY_LOST_ANSWER.has(error.status))
      )
    ) {
      throw error
    }
    return reconcileScreeningQuarantineBatch(decisions, actor, error)
  }
  return screeningQuarantineBatchExecuteResponseSchema.parse(payload)
}

/**
 * Report what a batch whose answer was lost actually recorded (#3042).
 *
 * The read-back is the read-only batch preview of the same decisions: an item
 * Platform recorded reads `already_applied`. A `not_found` item is `failed`:
 * applying a decision never removes its quarantine, so the batch cannot have
 * applied it. Nothing else can be confirmed: Platform may still be working
 * through the batch, and a released agent that has moved past `evaluating`
 * previews as a conflict. So every other item is `unconfirmed` with Platform's
 * current message, and the operator previews again before executing it.
 */
async function reconcileScreeningQuarantineBatch(
  decisions: ReturnType<typeof toPlatformBatchDecision>[],
  actor: string,
  uncertain: PlatformAdminError,
) {
  let preview: z.infer<typeof screeningQuarantineBatchPreviewResponseSchema>
  try {
    preview = screeningQuarantineBatchPreviewResponseSchema.parse(
      await platformAdminRequest('/api/v1/admin/screening-quarantines/batch-preview', {
        method: 'POST',
        actor,
        body: { decisions },
      }),
    )
  } catch (cause) {
    throw new PlatformAdminError(
      uncertain.failure,
      `${uncertain.message} Some decisions may have been applied, and reading them back failed too (${
        cause instanceof Error ? cause.message : String(cause)
      }). Preview the batch again before executing anything.`,
      uncertain.status,
      uncertain.errorCode,
    )
  }
  const lost =
    uncertain.failure === 'timeout' || uncertain.status === 504 || uncertain.status === 524
      ? 'timed out'
      : 'lost its answer'
  const items = preview.items.map((item) =>
    item.disposition === 'already_applied'
      ? {
          quarantine_id: item.quarantine_id,
          status: 'already_applied' as const,
          agent_status: item.resulting_agent_status,
          terminal_reconciliation: item.terminal_reconciliation,
          terminal_ruling: item.terminal_ruling,
          message: `Recorded on Platform (read back after the batch request ${lost}): ${item.message}`,
        }
      : item.disposition === 'not_found'
        ? {
            quarantine_id: item.quarantine_id,
            status: 'failed' as const,
            agent_status: null,
            terminal_reconciliation: false,
            terminal_ruling: null,
            message: `Not applied: ${item.message}`,
          }
        : {
            quarantine_id: item.quarantine_id,
            status: 'unconfirmed' as const,
            agent_status: null,
            // The preview's ruling is the proposed decision's, not an outcome.
            terminal_reconciliation: false,
            terminal_ruling: null,
            message: `Not confirmed after the batch request ${lost}; Platform may still be applying it. Preview again before executing it. Platform reports: ${item.message}`,
          },
  )
  const count = (status: (typeof items)[number]['status']) =>
    items.filter((item) => item.status === status).length
  return screeningQuarantineBatchExecuteResponseSchema.parse({
    items,
    applied_count: 0,
    already_applied_count: count('already_applied'),
    failed_count: count('failed'),
    unconfirmed_count: count('unconfirmed'),
    reconciled_after: uncertain.failure === 'server' ? 'gateway' : uncertain.failure,
  })
}

export async function fetchScreeningDisputes(
  status: 'pending' | 'resolved' | 'all',
  limit = 200,
  offset = 0,
) {
  const query = new URLSearchParams({
    status,
    limit: String(limit),
    offset: String(offset),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-disputes?${query.toString()}`,
  )
  return screeningDisputeListSchema.parse(payload)
}

export async function resolveScreeningDispute(rawInput: unknown, actor: string) {
  const input = resolveScreeningDisputeInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-disputes/${encodeURIComponent(input.disputeId)}/resolve`,
    {
      method: 'POST',
      actor,
      body: { resolution: input.resolution, reason: input.reason },
    },
  )
  return resolveScreeningDisputeResponseSchema.parse(payload)
}

async function fetchCopyReviewCurrentComparison(agentId: string) {
  try {
    const payload = await platformAdminRequest(
      `/api/v1/admin/copy-reviews/${encodeURIComponent(agentId)}/current-comparison`,
    )
    return copyReviewCurrentComparisonSchema.parse(payload)
  } catch (cause) {
    return unavailableCopyReviewComparison(
      cause instanceof Error ? cause.message : 'Current comparison is unavailable',
    )
  }
}

// Assembling the console list fans out one current-comparison per pending
// row against the platform (and the subnet database behind it). Cache the
// assembled result per isolate with a short TTL and share concurrent builds,
// so operators refreshing or several open tabs cost one fan-out per minute
// instead of one per view. Resolutions invalidate immediately.
const COPY_REVIEWS_CACHE_TTL_MS = 60_000
const copyReviewsCache = new Map<CopyReviewGeneration, {
  promise: ReturnType<typeof buildCopyReviews>
  expiresAt: number
}>()

export function invalidateCopyReviewsCache() {
  copyReviewsCache.clear()
}

export function fetchCopyReviews(generation: CopyReviewGeneration = 'active') {
  const cached = copyReviewsCache.get(generation)
  if (cached && cached.expiresAt > Date.now()) {
    return cached.promise
  }
  const promise = buildCopyReviews(generation).catch((cause) => {
    copyReviewsCache.delete(generation)
    throw cause
  })
  copyReviewsCache.set(generation, {
    promise,
    expiresAt: Date.now() + COPY_REVIEWS_CACHE_TTL_MS,
  })
  return promise
}

async function buildCopyReviews(generation: CopyReviewGeneration) {
  const query = new URLSearchParams({
    status: 'pending',
    generation,
    limit: '200',
    offset: '0',
    // Platforms with #163 embed the comparison per row, making the whole
    // console list ONE platform request. Older platforms ignore the param
    // and return null comparisons, handled by the fan-out fallback below.
    include: 'current_comparison',
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews?${query.toString()}`,
  )
  const reviews = copyReviewListSchema.parse(payload)

  // Fallback for rows without an embedded comparison: bounded fan-out that
  // fails each comparison closed so one legacy row can never turn into a
  // page outage or an unsafe bulk-clear candidate.
  const items = []
  const concurrency = 6
  for (let index = 0; index < reviews.items.length; index += concurrency) {
    const chunk = reviews.items.slice(index, index + concurrency)
    const comparisons = await Promise.all(
      chunk.map((item) =>
        item.current_comparison
          ? Promise.resolve(item.current_comparison)
          : fetchCopyReviewCurrentComparison(item.agent_id),
      ),
    )
    items.push(
      ...chunk.map((item, chunkIndex) => ({
        ...item,
        current_comparison: comparisons[chunkIndex],
      })),
    )
  }

  return copyReviewConsoleListSchema.parse({
    ...reviews,
    items,
    bulk_eligible_count: items.filter((item) => item.current_comparison.bulk_eligible).length,
  })
}

/**
 * The real operator review queue: every unresolved ATH hold, oldest first.
 *
 * Deliberately NOT `fetchCopyReviews`. That one is the console's view: it
 * caches for 60s, forces `include=current_comparison`, and fans out a
 * per-row comparison for any row the platform did not embed. None of that is
 * what enumerating a queue needs, and the cache would let a hold opened or
 * resolved seconds ago read as the opposite for a minute.
 */
export async function fetchAthReviewQueue(
  rawInput: unknown,
  limit: number,
  offset: number,
) {
  const input = athReviewQueueInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    // Both pinned, not defaulted: see athReviewQueueInputSchema for why a
    // queue must not be filterable by review status or scoring generation.
    status: 'pending',
    generation: 'all',
    // SN-499: holds whose reference was public before the held upload come
    // first (forks of a public release), each tier oldest first.
    order: 'public_reference_first',
    limit: String(limit),
    offset: String(offset),
  })
  if (input.reviewKind) query.set('review_kind', input.reviewKind)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews?${query.toString()}`,
  )
  return copyReviewListSchema.parse(payload)
}

export async function resolveCopyReview(rawInput: unknown, actor: string) {
  const input = resolveCopyReviewInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/${encodeURIComponent(input.agentId)}/resolve`,
    {
      method: 'POST',
      actor,
      body: { resolution: input.resolution, reason: input.reason },
    },
  )
  invalidateCopyReviewsCache()
  return resolveCopyReviewResponseSchema.parse(payload)
}

export async function fetchAthReview(rawInput: unknown) {
  const input = getAthReviewInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/${encodeURIComponent(input.agentId)}/audit`,
  )
  return athReviewAuditSchema.parse(payload)
}

export async function fetchAthPrecedents(
  rawInput: unknown,
  limit: number,
  offset: number,
) {
  const input = searchAthPrecedentsInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    status: 'resolved',
    limit: String(limit),
    offset: String(offset),
  })
  if (input.query) query.set('q', input.query)
  if (input.resolution) query.set('resolution', input.resolution)
  if (input.reviewKind) query.set('review_kind', input.reviewKind)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/precedents?${query.toString()}`,
  )
  return athPrecedentListSchema.parse(payload)
}

export async function openAthReview(rawInput: unknown, actor: string) {
  const input = openAthReviewInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/${encodeURIComponent(input.agentId)}/open`,
    {
      method: 'POST',
      actor,
      body: {
        expected_sha256: input.expectedSha256,
        expected_score_count: input.expectedScoreCount,
        reason: input.reason,
      },
    },
  )
  invalidateCopyReviewsCache()
  return openAthReviewResponseSchema.parse(payload)
}

export async function createAthRulingsUpload(actor: string) {
  const payload = await platformAdminRequest('/api/v1/admin/ath-rulings/upload-url', {
    method: 'POST',
    actor,
    body: {},
  })
  return athRulingsUploadResponseSchema.parse(payload)
}

export async function previewAthRulingsBatch(rawInput: unknown, actor: string) {
  const input = previewAthRulingsBatchInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/ath-rulings/batch-preview', {
    method: 'POST',
    actor,
    body: {
      upload_key: input.uploadKey ?? null,
      rulings: input.rulings ?? null,
      source: input.source ?? null,
    },
    // Fifty rows each re-read the board; give the dry run room.
    timeoutMs: 60_000,
  })
  return athRulingsPreviewResponseSchema.parse(payload)
}

export async function executeAthRulingsBatch(rawInput: unknown, actor: string) {
  const input = executeAthRulingsBatchInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/ath-rulings/batch-execute', {
    method: 'POST',
    actor,
    body: {
      preview_token: input.previewToken,
      confirmation: input.confirmation,
      rulings: input.rulings ?? null,
    },
    timeoutMs: 120_000,
  })
  invalidateCopyReviewsCache()
  return athRulingsExecuteResponseSchema.parse(payload)
}

export async function fetchScreeningSubmissions(
  limit = 200,
  offset = 0,
  generation: 'active' | 'all' = 'active',
  rawFilters: unknown = {},
) {
  const filters = screeningSubmissionFiltersSchema.parse(rawFilters)
  const query = new URLSearchParams({
    generation,
    limit: String(limit),
    offset: String(offset),
  })
  const scalar: Array<[string, string | undefined]> = [
    ['agent_name', filters.agentName],
    ['agent_name_prefix', filters.agentNamePrefix],
    ['miner_hotkey', filters.minerHotkey],
    ['miner_coldkey', filters.minerColdkey],
    ['artifact_sha256', filters.artifactSha256],
    ['submitted_after', filters.submittedAfter],
    ['submitted_before', filters.submittedBefore],
  ]
  for (const [key, value] of scalar) {
    if (value !== undefined) query.set(key, value)
  }
  for (const status of filters.agentStatus ?? []) query.append('agent_status', status)
  for (const code of filters.screeningReasonCode ?? []) {
    query.append('screening_reason_code', code)
  }
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions?${query.toString()}`,
  )
  return screeningSubmissionListSchema.parse(payload)
}

export async function fetchScreeningSubmission(rawInput: unknown) {
  const input = screeningSubmissionLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}`,
  )
  return screeningSubmissionSchema.parse(payload)
}

export async function fetchScreeningFailureDiagnostic(rawInput: unknown, actor: string) {
  const input = screeningFailureDiagnosticInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/attempts/${encodeURIComponent(input.attemptId)}/failure-diagnostic`,
    { actor },
  )
  return screeningFailureDiagnosticSchema.parse(payload)
}

export async function fetchAdjudicationAttempts(rawInput: unknown) {
  const input = adjudicationAttemptsInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    lookback_hours: String(input.lookbackHours),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-adjudication-attempts?${query.toString()}`,
  )
  return adjudicationAttemptsSchema.parse(payload)
}

export async function fetchScreeningReviewCost(rawInput: unknown) {
  const input = screeningReviewCostInputSchema.parse(rawInput)
  const query = new URLSearchParams({ lookback_days: String(input.lookbackDays) })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-review-cost?${query.toString()}`,
  )
  return screeningReviewCostSchema.parse(payload)
}

export async function fetchScreeningReviewBudget(rawInput: unknown) {
  const input = screeningReviewBudgetInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-attempts/${encodeURIComponent(input.attemptId)}/review-budget`,
  )
  return screeningReviewBudgetSchema.parse(payload)
}

export async function fetchScreeningVerificationReadiness(rawInput: unknown, actor: string) {
  const input = screeningFailureDiagnosticInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/attempts/${encodeURIComponent(input.attemptId)}/verification-readiness`,
    { actor },
  )
  return screeningVerificationReadinessSchema.parse(payload)
}

export async function fetchV13GenerationGroup(rawInput: unknown) {
  const input = v13GenerationGroupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/v13-private-generation/groups/${encodeURIComponent(input.groupId)}` +
      (input.role ? `/packages/${encodeURIComponent(input.role)}` : ''),
  )
  return input.role
    ? v13GroupPackageSchema.parse(payload)
    : v13GenerationGroupSchema.parse(payload)
}

export async function listV13BenignApprovals(rawInput: unknown) {
  const input = listV13BenignApprovalsInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/v13-private-generation/known-benign-approvals?limit=${input.limit}&offset=${input.offset}`,
  )
  return v13BenignApprovalSchema.array().parse(payload)
}

export async function fetchV13BenignApproval(rawInput: unknown) {
  const input = v13BenignApprovalLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/v13-private-generation/known-benign-approvals/${encodeURIComponent(input.approvalId)}`,
  )
  return v13BenignApprovalSchema.parse(payload)
}

export async function fetchV13ReplayPrivateGroup(rawInput: unknown) {
  const input = v13ReplayPrivateLookupInputSchema.parse(rawInput)
  const base = `/api/v1/admin/v13-private-generation/replays/${encodeURIComponent(input.replayId)}`
  const payload = await platformAdminRequest(
    input.role ? `${base}/packages/${encodeURIComponent(input.role)}` : `${base}/group`,
  )
  return input.role
    ? v13ReplayPackageSchema.parse(payload)
    : v13ReplayGroupSchema.parse(payload)
}

export async function fetchV13ReplayPrivateReceipt(rawInput: unknown) {
  const input = v13ReplayPrivateLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-verification-replays/${encodeURIComponent(input.replayId)}/private-receipt`,
  )
  return v13ReplayPrivateReceiptSchema.parse(payload)
}

export async function fetchV13ReplayPrivateStatistics(rawInput: unknown) {
  const input = v13ReplayPrivateLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-verification-replays/${encodeURIComponent(input.replayId)}/private-statistics`,
  )
  return v13PrivateStatisticsSchema.parse(payload)
}

export async function fetchScreeningReviewDeadline(rawInput: unknown) {
  const input = screeningSubmissionLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/review-deadline`,
  )
  return screeningReviewDeadlineDiagnosticSchema.parse(payload)
}

export async function fetchScreeningFailureSummary(rawInput: unknown = {}) {
  const input = summarizeScreeningFailuresInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    generation: input.generation,
    example_limit: String(input.exampleLimit),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-failures?${query.toString()}`,
  )
  return screeningFailureSummarySchema.parse(payload)
}

/**
 * Signed owner links for one miner hotkey.
 *
 * The link is symmetric — two hotkeys, both endpoints signed, no direction —
 * and each endpoint proves its half with either its own hotkey or the coldkey
 * bound to it by payment records. That makes it a stronger ownership signal
 * than the payment-coldkey inference a reviewer otherwise falls back on: a
 * shared coldkey says the same wallet paid, a signature says the key holder
 * signed. `evidence_grade` reports how much of the proof was hotkey-side, but
 * it is reviewer context and does not gate anything.
 *
 * It is also narrow: the platform uses the link to exempt near-duplicate
 * plagiarism screening between the two hotkeys' submissions, and for nothing
 * else — emission-slot allocation stays partitioned by payment-time coldkey.
 * Only direct links are reported; the relation is not transitive.
 *
 * Revoked links come back with the rest and are marked, because the question a
 * dispute turns on is whether the link was live when the submission under
 * review was made, not whether it is live now. An unknown hotkey answers with
 * empty lists rather than an error.
 *
 * This should later fold into `get_miner_owner_footprint` (in flight, not
 * merged) so a reviewer gets the proven link and the payment-record inference
 * from one call instead of correlating two.
 */
export async function fetchOwnerAttestations(rawInput: unknown) {
  const input = ownerAttestationLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/owner-attestations/${encodeURIComponent(input.hotkey)}`,
  )
  return ownerAttestationsSchema.parse(payload)
}

export async function rescreenRejectedSubmission(
  rawInput: unknown,
  actor: string,
) {
  const input = rescreenRejectedSubmissionInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/rescreen`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_score_count: input.expectedScoreCount,
      },
    },
  )
  return rescreenRejectedSubmissionResponseSchema.parse(payload)
}

export async function retryFailedScreeningNow(rawInput: unknown, actor: string) {
  const input = retryFailedScreeningNowInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/retry-now`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_score_count: input.expectedScoreCount,
        expected_attempt_id: input.expectedAttemptId,
        force_full_review: input.forceFullReview,
        review_settings_revision: input.reviewSettingsRevision,
        confirmation: input.confirmation,
      },
    },
  )
  return retryFailedScreeningNowResponseSchema.parse(payload)
}

export async function expireRunningScreening(rawInput: unknown, actor: string) {
  const input = expireRunningScreeningInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/expire-running`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_score_count: input.expectedScoreCount,
        expected_attempt_id: input.expectedAttemptId,
      },
    },
  )
  return expireRunningScreeningResponseSchema.parse(payload)
}

export async function rejectScreeningSubmission(rawInput: unknown, actor: string) {
  const input = rejectScreeningSubmissionInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/reject`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_score_count: input.expectedScoreCount,
        expected_attempt_id: input.expectedAttemptId,
        confirmation: input.confirmation,
      },
    },
  )
  return rejectScreeningSubmissionResponseSchema.parse(payload)
}

export async function amendQuarantineRejectReason(rawInput: unknown, actor: string) {
  const input = amendQuarantineRejectReasonInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-quarantines/${encodeURIComponent(input.quarantineId)}/amend-reason`,
    {
      method: 'POST',
      actor,
      body: {
        expected_agent_id: input.expectedAgentId,
        expected_artifact_sha256: input.expectedArtifactSha256,
        expected_attempt_id: input.expectedAttemptId,
        expected_reason: input.expectedReason,
        reason: input.reason,
        confirmation: input.confirmation,
      },
    },
  )
  return amendQuarantineRejectReasonResponseSchema.parse(payload)
}

export async function fetchScreeningArtifact(rawInput: unknown, actor: string) {
  const input = screeningArtifactInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/artifact`,
    { actor },
  )
  return screeningArtifactSchema.parse(payload)
}

// The exact stored agent tarball (any status), as one digest-verified base64
// chunk. Platform audits every chunk under the operator actor.
export async function downloadScreeningArtifact(rawInput: unknown, actor: string) {
  const input = screeningArtifactDownloadInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    offset: String(input.offset),
    max_bytes: String(input.maxBytes),
  })
  return archiveChunkSchema.parse(
    await platformAdminRequest(
      `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/artifact-bytes?${query}`,
      { actor, timeoutMs: ARCHIVE_CHUNK_TIMEOUT_MS },
    ),
  )
}

export async function fetchValidatorAssignments(rawInput: unknown = {}) {
  const input = validatorAssignmentListInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/validator-assignments?generation=${input.generation}`,
  )
  return validatorAssignmentListSchema.parse(payload)
}

export async function releaseValidatorAssignment(rawInput: unknown, actor: string) {
  const input = releaseValidatorAssignmentInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/validator-assignments/${encodeURIComponent(input.agentId)}/${encodeURIComponent(input.validatorHotkey)}/release`,
    {
      method: 'POST',
      actor,
      body: {
        expected_deadline: input.expectedDeadline,
        reason: input.reason,
      },
    },
  )
  return releaseValidatorAssignmentResponseSchema.parse(payload)
}

export async function fetchValidationRetry(rawInput: unknown) {
  const input = validationRetryLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}`,
  )
  return validationRetryDetailSchema.parse(payload)
}

export async function retryValidation(rawInput: unknown, actor: string) {
  const input = retryValidationInputSchema.parse(rawInput)
  const identity = [input.agentId, actor, input.reason, input.expectedSnapshot]
  if (input.targetValidatorHotkey) identity.push(input.targetValidatorHotkey)
  const requestId = await deriveRequestId('validation-retry', identity)
  type RetryRequest = PlatformOperations['retry_validation_after_infrastructure_failure_api_v1_admin_validation_retries__agent_id__retry_post']['requestBody']['content']['application/json']
  const action = input.targetValidatorHotkey ? 'retry-targeted' : 'retry'
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/${action}`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        reason: input.reason,
        acknowledge_provider_outage: input.acknowledgeProviderOutage,
        ...(input.targetValidatorHotkey
          ? { target_validator_hotkey: input.targetValidatorHotkey }
          : {}),
      } satisfies RetryRequest,
    },
  )
  return retryValidationResponseSchema.parse(payload)
}

export async function withdrawValidation(rawInput: unknown, actor: string) {
  const input = withdrawValidationInputSchema.parse(rawInput)
  const requestId = await deriveRequestId('validation-withdraw', [
    input.agentId,
    actor,
    input.reason,
    input.expectedSnapshot,
  ])
  type WithdrawRequest = PlatformOperations['withdraw_failed_validation_from_queue_api_v1_admin_validation_retries__agent_id__withdraw_post']['requestBody']['content']['application/json']
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/withdraw`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        reason: input.reason,
        confirmation: input.confirmation,
      } satisfies WithdrawRequest,
    },
  )
  return withdrawValidationResponseSchema.parse(payload)
}

export async function evictValidation(rawInput: unknown, actor: string) {
  const input = evictValidationInputSchema.parse(rawInput)
  // A distinct namespace from 'validation-withdraw' on purpose. The platform
  // stores both routes' request ids as the primary key of one shared table, so
  // an eviction deriving the withdrawal's key would be answered as a replay of
  // a different action. Distinct namespaces keep replay meaning exactly what it
  // says: the same operator re-issuing the same eviction against the same state.
  const requestId = await deriveRequestId('validation-evict', [
    input.agentId,
    actor,
    input.reason,
    input.expectedSnapshot,
  ])
  type EvictRequest = PlatformOperations['evict_submission_from_validator_queue_api_v1_admin_validation_retries__agent_id__evict_post']['requestBody']['content']['application/json']
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/evict`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        reason: input.reason,
        confirmation: input.confirmation,
      } satisfies EvictRequest,
    },
  )
  return evictValidationResponseSchema.parse(payload)
}

export async function reinstateValidation(rawInput: unknown, actor: string) {
  const input = reinstateValidationInputSchema.parse(rawInput)
  // Its own namespace, for the same reason 'validation-evict' is not
  // 'validation-withdraw' — and here the stakes are the opposite direction. A
  // reinstatement that derived the eviction's key would collide with the very
  // action it reverses, so re-sending a reversal could be answered as a replay
  // of the eviction. Distinct namespaces keep 'idempotent' meaning the same
  // operator re-issuing the same reinstatement against the same state.
  const requestId = await deriveRequestId('validation-reinstate', [
    input.agentId,
    actor,
    input.reason,
    input.expectedSnapshot,
  ])
  type ReinstateRequest = PlatformOperations['reinstate_removed_submission_to_validator_queue_api_v1_admin_validation_retries__agent_id__reinstate_post']['requestBody']['content']['application/json']
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/reinstate`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        reason: input.reason,
        confirmation: input.confirmation,
      } satisfies ReinstateRequest,
    },
  )
  return reinstateValidationResponseSchema.parse(payload)
}

export async function fetchStuckSubmissions(rawInput: unknown) {
  const input = listStuckSubmissionsInputSchema.parse(rawInput)
  const query = new URLSearchParams()
  query.set('generation', input.generation)
  for (const state of input.state ?? []) {
    query.append('state', state)
  }
  query.set('limit', String(input.limit))
  query.set('offset', String(input.offset))
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries?${query}`,
  )
  return stuckSubmissionsListSchema.parse(payload)
}

export async function fetchLeaseRevocations(rawInput: unknown) {
  const input = listLeaseRevocationsInputSchema.parse(rawInput)
  const query = new URLSearchParams()
  if (input.agentId) query.set('agent_id', input.agentId)
  if (input.validatorHotkey) query.set('validator_hotkey', input.validatorHotkey)
  // `action` and `context` are repeated query parameters on the platform side
  // (`Annotated[list[str] | None, Query()]`), so they are appended, not set.
  for (const action of input.action ?? []) query.append('action', action)
  for (const context of input.context ?? []) query.append('context', context)
  if (input.since) query.set('since', input.since)
  query.set('limit', String(input.limit))
  query.set('offset', String(input.offset))
  const payload = await platformAdminRequest(
    `/api/v1/admin/lease-revocations?${query}`,
  )
  return leaseRevocationsListSchema.parse(payload)
}

export async function batchRetryValidation(rawInput: unknown, actor: string) {
  const input = batchRetryValidationInputSchema.parse(rawInput)
  // Same derivation as the single retry, so retrying one agent through either
  // tool with the same reason and snapshot is one request, not two.
  const items = await Promise.all(
    input.items.map(async (item) => ({
      agent_id: item.agentId,
      request_id: await deriveRequestId('validation-retry', [
        item.agentId,
        actor,
        input.reason,
        item.expectedSnapshot,
      ]),
      expected_snapshot: item.expectedSnapshot,
    })),
  )
  const payload = await platformAdminRequest(
    '/api/v1/admin/validation-retries/batch-retry',
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        items,
        acknowledge_provider_outage: input.acknowledgeProviderOutage,
      },
    },
  )
  return batchRetryValidationResponseSchema.parse(payload)
}

export async function fetchAgentScoringReadiness(rawInput: unknown) {
  const input = agentScoringReadinessInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(input.agentId)}/scoring-readiness`,
  )
  return agentScoringReadinessSchema.parse(payload)
}

export async function fetchValidatorScoreReplacement(rawInput: unknown) {
  const input = validatorScoreReplacementLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/validators/${encodeURIComponent(input.validatorHotkey)}`,
  )
  return validatorScoreReplacementDetailSchema.parse(payload)
}

export async function replaceValidatorScore(rawInput: unknown, actor: string) {
  const input = replaceValidatorScoreInputSchema.parse(rawInput)
  const requestId = await deriveRequestId('score-replacement', [
    input.agentId,
    input.validatorHotkey,
    actor,
    input.reason,
    input.expectedSnapshot,
    input.expectedRunId,
  ])
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/validators/${encodeURIComponent(input.validatorHotkey)}/replace-score`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        expected_run_id: input.expectedRunId,
        reason: input.reason,
      },
    },
  )
  return replaceValidatorScoreResponseSchema.parse(payload)
}

export async function fetchScoreOutliers(rawInput: unknown) {
  const input = scoreOutlierFiltersSchema.parse(rawInput)
  const query = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  const payload = await platformAdminRequest(`/api/v1/admin/score-outliers?${query}`)
  return scoreOutlierListSchema.parse(payload)
}

export async function fetchV9ContractRetests(rawInput: unknown) {
  const input = v9ContractRetestFiltersSchema.parse(rawInput)
  const query = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  const payload = await platformAdminRequest(`/api/v1/admin/v9-contract-retests?${query}`)
  return v9ContractRetestListSchema.parse(payload)
}

export async function queueValidatorScoreRetests(rawInput: unknown, actor: string) {
  const input = queueValidatorScoreRetestsInputSchema.parse(rawInput)
  const items = await Promise.all(
    input.items.map(async (item) => ({
      agent_id: item.agentId,
      request_id: await deriveRequestId('score-replacement', [
        item.agentId,
        input.validatorHotkey,
        ...(input.basis === 'v9_contract_mismatch' ? [input.basis] : []),
        actor,
        input.reason,
        item.expectedSnapshot,
        item.expectedRunId,
      ]),
      expected_snapshot: item.expectedSnapshot,
      expected_run_id: item.expectedRunId,
    })),
  )
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/validators/${encodeURIComponent(input.validatorHotkey)}/queue-score-retests`,
    {
      method: 'POST',
      actor,
      body:
        input.basis === 'v9_contract_mismatch'
          ? {
              reason: input.reason,
              basis: input.basis,
              confirmation: input.confirmation,
              items,
            }
          : { reason: input.reason, items },
    },
  )
  return queueValidatorScoreRetestsResponseSchema.parse(payload)
}

export async function releaseValidatorScoreRetest(rawInput: unknown, actor: string) {
  const input = releaseValidatorScoreRetestInputSchema.parse(rawInput)
  const requestId = await deriveRequestId('score-retest-release', [
    input.agentId,
    input.validatorHotkey,
    actor,
    input.reason,
    input.expectedSnapshot,
    input.expectedDeadline,
  ])
  const payload = await platformAdminRequest(
    `/api/v1/admin/validation-retries/${encodeURIComponent(input.agentId)}/validators/${encodeURIComponent(input.validatorHotkey)}/release-ticket`,
    {
      method: 'POST',
      actor,
      body: {
        request_id: requestId,
        expected_snapshot: input.expectedSnapshot,
        expected_deadline: input.expectedDeadline,
        reason: input.reason,
      },
    },
  )
  return releaseValidatorScoreRetestResponseSchema.parse(payload)
}

export async function fetchStrandedPreviousEra(rawInput: unknown) {
  const input = strandedPreviousEraInputSchema.parse(rawInput ?? {})
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    owner_best_only: String(input.ownerBestOnly),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/stranded-previous-era?${params.toString()}`,
  )
  return strandedPreviousEraSchema.parse(payload)
}

export async function fetchBenchSwitchCarryover(rawInput: unknown) {
  const { desiredVersion } = benchSwitchCarryoverInputSchema.parse(rawInput ?? {})
  const query = desiredVersion === undefined ? '' : `?desired_version=${desiredVersion}`
  return benchSwitchCarryoverSchema.parse(
    await platformAdminRequest(`/api/v1/admin/benchmark-rollout/switch-carryover${query}`),
  )
}

export async function fetchStrandedAdmissions(rawInput: unknown) {
  const input = strandedAdmissionsInputSchema.parse(rawInput ?? {})
  const params = new URLSearchParams()
  if (input.agentId) params.set('agent_id', input.agentId.toLowerCase())
  const query = params.toString()
  const payload = await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/stranded-previous-era/admissions${query ? `?${query}` : ''}`,
  )
  return strandedAdmissionsSchema.parse(payload)
}

export async function admitStrandedSubmission(actor: string, rawInput: unknown) {
  const input = admitStrandedSubmissionInputSchema.parse(rawInput)
  const agentId = input.agentId.toLowerCase()
  type AdmitRequest = PlatformOperations['admit_stranded_previous_era_api_v1_admin_benchmark_rollout_stranded_previous_era__agent_id__admit_post']['requestBody']['content']['application/json']
  const payload = await platformAdminRequest(
    `/api/v1/admin/benchmark-rollout/stranded-previous-era/${encodeURIComponent(agentId)}/admit`,
    {
      method: 'POST',
      actor,
      // Admission may render one active-version dataset before committing.
      timeoutMs: 120_000,
      body: {
        actor,
        reason: input.reason,
        confirmation: input.confirmation,
        expected_active_version: input.expectedActiveVersion,
        expected_sha256: input.expectedSha256.toLowerCase(),
        expected_previous_score_count: input.expectedPreviousScoreCount,
        // Omitted (not null) when unset, so an older Platform sees the body
        // it always did.
        ...(input.category == null ? {} : { category: input.category }),
      } satisfies AdmitRequest,
    },
  )
  return strandedAdmissionResponseSchema.parse(payload)
}

export async function fetchBenchmarkContractRefresh(rawInput: unknown) {
  const input = benchmarkContractRefreshLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/refresh-benchmark-contract`,
  )
  return benchmarkContractRefreshDetailSchema.parse(payload)
}

export async function refreshBenchmarkContract(rawInput: unknown, actor: string) {
  const input = refreshBenchmarkContractInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/refresh-benchmark-contract`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_bench_version: input.expectedBenchVersion,
        expected_dataset_sha256: input.expectedDatasetSha256,
        expected_score_count: input.expectedScoreCount,
      },
    },
  )
  return refreshBenchmarkContractResponseSchema.parse(payload)
}

export async function fetchScreenedImageRebuild(rawInput: unknown) {
  const input = screenedImageRebuildLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/rebuild-screened-image`,
  )
  return screenedImageRebuildDetailSchema.parse(payload)
}

export async function rebuildScreenedImage(rawInput: unknown, actor: string) {
  const input = rebuildScreenedImageInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/rebuild-screened-image`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_bench_version: input.expectedBenchVersion,
        expected_score_count: input.expectedScoreCount,
        expected_image_sha256: input.expectedImageSha256,
        expected_image_upload_id: input.expectedImageUploadId,
      },
    },
  )
  return rebuildScreenedImageResponseSchema.parse(payload)
}

export async function fetchBenchmarkContractMigration(rawInput: unknown) {
  const input = benchmarkContractMigrationLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/migrate-benchmark-contract`,
  )
  return benchmarkContractMigrationDetailSchema.parse(payload)
}

export async function migrateBenchmarkContract(rawInput: unknown, actor: string) {
  const input = migrateBenchmarkContractInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/migrate-benchmark-contract`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_source_bench_version: 2,
        expected_target_bench_version: 3,
        expected_source_dataset_sha256: input.expectedSourceDatasetSha256,
        expected_source_score_count: 0,
        expected_target_score_count: 0,
      },
    },
  )
  return migrateBenchmarkContractResponseSchema.parse(payload)
}

export async function fetchBenchmarkRolloutQualification(rawInput: unknown) {
  const input = benchmarkRolloutQualificationLookupInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/qualify-benchmark-rollout`,
  )
  return benchmarkRolloutQualificationDetailSchema.parse(payload)
}

export async function qualifyBenchmarkRollout(rawInput: unknown, actor: string) {
  const input = qualifyBenchmarkRolloutInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/qualify-benchmark-rollout`,
    {
      method: 'POST',
      actor,
      body: {
        reason: input.reason,
        expected_sha256: input.expectedSha256,
        expected_rollout_id: input.expectedRolloutId,
        expected_total_score_count: input.expectedTotalScoreCount,
        expected_source_score_count: input.expectedSourceScoreCount,
        expected_target_score_count: input.expectedTargetScoreCount,
      },
    },
  )
  return qualifyBenchmarkRolloutResponseSchema.parse(payload)
}

export async function fetchScreeningQuarantineContext(rawInput: unknown) {
  const input = quarantineContextInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-quarantines/${encodeURIComponent(input.quarantineId)}/context`,
  )
  return screeningQuarantineContextSchema.parse(payload)
}

export async function fetchQuarantineSourceFiles(rawInput: unknown, actor: string) {
  const input = sourceListingInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/source-files`,
    { actor },
  )
  return sourceListingSchema.parse(payload)
}

export async function fetchQuarantineSourceExcerpt(rawInput: unknown, actor: string) {
  const input = sourceExcerptInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    path: input.path,
    start_line: String(input.startLine),
    end_line: String(input.endLine),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/source-file?${query.toString()}`,
    { actor },
  )
  return sourceExcerptSchema.parse(payload)
}

/**
 * Grep one screened artifact's readable source in a single request.
 *
 * Paging is server-side: the platform scans the whole archive, orders matches
 * by `(path, line)`, and returns the requested window with `has_more`, so an
 * operator can widen a page without the rows shifting underneath them.
 */
export async function searchQuarantineSource(
  rawInput: unknown,
  actor: string,
  limit: number,
  offset: number,
) {
  const input = sourceSearchInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    pattern: input.pattern,
    mode: input.mode,
    ignore_case: String(input.ignoreCase),
    context: String(input.context),
    limit: String(limit),
    offset: String(offset),
  })
  if (input.pathGlob) query.set('path_glob', input.pathGlob)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/source-search?${query.toString()}`,
    { actor },
  )
  return sourceSearchResultSchema.parse(payload)
}

export async function fetchCopyReviewSourceDiff(rawInput: unknown, actor: string) {
  const input = sourceDiffInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/${encodeURIComponent(input.agentId)}/source-diff`,
    { actor },
  )
  return sourceDiffManifestSchema.parse(payload)
}

export async function fetchCopyReviewSourceDiffFile(rawInput: unknown, actor: string) {
  const input = sourceDiffFileInputSchema.parse(rawInput)
  const query = new URLSearchParams({ path: input.path })
  const payload = await platformAdminRequest(
    `/api/v1/admin/copy-reviews/${encodeURIComponent(input.agentId)}/source-diff/file?${query.toString()}`,
    { actor },
  )
  return sourceDiffFileDetailSchema.parse(payload)
}

export async function fetchScreeningReviewLineage(rawInput: unknown, actor: string) {
  const input = screeningReviewLineageInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-attempts/${encodeURIComponent(input.attemptId)}/review-lineage`,
    { actor },
  )
  return screeningReviewLineageSchema.parse(payload)
}

export async function fetchLineageSourceDiff(rawInput: unknown, actor: string) {
  const input = lineageSourceDiffInputSchema.parse(rawInput)
  const query = new URLSearchParams({ reference_agent_id: input.referenceAgentId })
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(input.agentId)}/lineage-source-diff?${query.toString()}`,
    { actor },
  )
  return sourceDiffManifestSchema.parse(payload)
}

export async function fetchLineageSourceDiffFile(rawInput: unknown, actor: string) {
  const input = lineageSourceDiffFileInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    reference_agent_id: input.referenceAgentId,
    path: input.path,
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(input.agentId)}/lineage-source-diff/file?${query.toString()}`,
    { actor },
  )
  return sourceDiffFileDetailSchema.parse(payload)
}

// --- Production score reads ----------------------------------------------
//
// Rank and composite match the public score ledger. Names do not: the public
// board strikes colliding handles after an upheld claim. When an admin token
// is configured, operators read GET /admin/leaderboard so stored names stay
// visible. Read-only MCP grants without that token still use the public board.

async function fetchLeaderboardSnapshot(benchVersion?: number) {
  const suffix = benchVersion === undefined ? '' : `?bench_version=${benchVersion}`
  const hasAdminToken = hasPlatformAdminAuth()
  const payload = hasAdminToken
    ? await platformAdminRequest(`/api/v1/admin/leaderboard${suffix}`)
    : await platformPublicRequest(`/api/v1/public/leaderboard${suffix}`)
  return publicLeaderboardSchema.parse(payload)
}

type PublicLeaderboard = ReturnType<typeof publicLeaderboardSchema.parse>

function resolveBoardAgent(
  board: PublicLeaderboard,
  input: { agentId?: string; minerHotkey?: string },
) {
  if (input.agentId) {
    return {
      agentId: input.agentId,
      entry: board.entries.find((entry) => entry.agent_id === input.agentId) ?? null,
    }
  }
  const entry = board.entries.find((candidate) => candidate.miner_hotkey === input.minerHotkey)
  if (!entry) {
    throw new Error(
      `No leaderboard submission found for miner hotkey ${input.minerHotkey}. ` +
        'Pass the agent UUID to read scores for a submission that is not the ' +
        "miner's current leaderboard row.",
    )
  }
  return { agentId: entry.agent_id, entry }
}

async function fetchPublicAgentScores(agentId: string) {
  const payload = await platformPublicRequest(
    `/api/v1/public/agent/${encodeURIComponent(agentId)}/scores`,
  )
  return publicAgentScoresSchema.parse(payload)
}

/**
 * The settled k=3 record, or null when the submission has not settled into one.
 *
 * The platform serves this endpoint only for a submission in a public status
 * (`scored` / `live`) and 404s everything else: still evaluating, below quorum,
 * or held for copy review. That 404 is a *state*, not an absence, so it is
 * returned as null and answered from the pre-quorum surface instead of being
 * re-raised as "no public scores for this agent" — a message an operator cannot
 * tell apart from a bad agent id.
 */
async function fetchSettledAgentScores(agentId: string) {
  try {
    return await fetchPublicAgentScores(agentId)
  } catch (error) {
    if (isPlatformPublicNotFound(error)) return null
    throw error
  }
}

/**
 * The in-progress view of a submission, from the same public ledger.
 *
 * This endpoint is keyed by agent id alone and exists for every submission the
 * platform has ever accepted, so its own 404 is the real "no such submission".
 */
async function fetchPublicSubmissionPipeline(agentId: string) {
  try {
    const payload = await platformPublicRequest(
      `/api/v1/public/agent/${encodeURIComponent(agentId)}/pipeline`,
    )
    return publicSubmissionPipelineSchema.parse(payload)
  } catch (error) {
    if (isPlatformPublicNotFound(error)) {
      throw new Error(
        `No submission exists with agent id ${agentId}. The platform holds ` +
          'neither a settled score record nor a scoring pipeline for it.',
      )
    }
    throw error
  }
}

/**
 * The rollout's promotion progress for the authoritative board, or null.
 *
 * Best-effort by design: this explains the board, it is not the board. A
 * rollout read that fails or returns an unrecognizable shape degrades to null
 * instead of failing the leaderboard an operator asked for.
 */
async function fetchRolloutPromotion() {
  try {
    const payload = await platformPublicRequest('/api/v1/public/bench/rollout')
    const parsed = leaderboardRolloutPromotionSchema.safeParse(payload)
    return parsed.success ? parsed.data : null
  } catch {
    return null
  }
}

export async function fetchScoreLeaderboard(rawInput: unknown) {
  const input = scoreLeaderboardInputSchema.parse(rawInput)
  // A historical board is a pinned past version: the live rollout's gates say
  // nothing about it, so only the authoritative board carries them.
  const [board, rolloutPromotion] = await Promise.all([
    fetchLeaderboardSnapshot(input.benchVersion),
    input.benchVersion === undefined ? fetchRolloutPromotion() : Promise.resolve(null),
  ])
  const filtered = board.entries.filter((entry) =>
    input.status === 'all' ? true : input.status === 'finalized' ? entry.finalized : !entry.finalized,
  )
  return scoreLeaderboardPageSchema.parse({
    generated_at: board.generated_at,
    current_bench_version: board.current_bench_version,
    scoring_bench_version: board.scoring_bench_version,
    emission_bench_version: board.emission_bench_version,
    active_bench_version: board.active_bench_version,
    desired_bench_version: board.desired_bench_version,
    rollout_promotion: rolloutPromotion,
    available_bench_versions: board.available_bench_versions,
    selection_mode: board.selection_mode,
    status: input.status,
    count: filtered.length,
    limit: input.limit,
    offset: input.offset,
    entries: filtered.slice(input.offset, input.offset + input.limit),
    emissions: board.emissions ?? null,
  })
}

/**
 * The scoring record of a submission that has not reached quorum.
 *
 * Built from the platform's own pre-quorum surface so Backroom invents no
 * third semantics: the accepted scores are exactly the rows the platform
 * publishes for a below-quorum submission, and the aggregate stays null for
 * exactly as long as the platform keeps it null. `finalized: false` is the same
 * word a leaderboard entry uses for the same state.
 *
 * Every dataset-pin field stays null on purpose. The pin is published with the
 * settled record; each accepted row below carries the exact seed it was graded
 * against, and deriving a submission-level pin from those rows would be
 * Backroom asserting something the ledger has not.
 */
function provisionalAgentScores({
  pipeline,
  board,
  entry,
  selection,
}: {
  pipeline: PublicSubmissionPipeline
  board: PublicLeaderboard
  entry: PublicLeaderboardEntry | null
  selection: BenchVersionSelection
}) {
  const rows = pipeline.provisional_scores.map((score) => ({
    // Withheld before quorum by the platform, not missing here. See
    // agentScoreRowSchema.
    validator_hotkey: null,
    run_id: null,
    tool_mean: null,
    memory_mean: null,
    median_ms: null,
    n: null,
    composite: score.composite,
    raw_composite: score.raw_composite ?? null,
    composite_breakdown: score.composite_breakdown ?? null,
    seed: score.seed,
    bench_version: score.bench_version ?? null,
    generated_at: score.accepted_at,
    transcript_sha256: score.transcript_sha256 ?? null,
    ...(score.dueling_breakdown ? { dueling_breakdown: score.dueling_breakdown } : {}),
  }))
  return agentScoresDetailSchema.parse({
    agent_id: pipeline.agent_id,
    miner_hotkey: entry?.miner_hotkey ?? null,
    status: pipeline.status,
    finalized: false,
    quorum: pipeline.quorum,
    dataset_seed: null,
    dataset_sha256: null,
    dataset_run_size: null,
    dataset_seed_block: null,
    dataset_seed_block_hash: null,
    ...selection,
    // The pipeline's own aggregate names its era (`score_bench_version`) and
    // stays null until that era settles, so it is the ledger value for that
    // one version and nothing else.
    ...splitScoresByBenchVersion({
      rows,
      selected: selection.selected_bench_version,
      quorum: pipeline.quorum,
      ledger: {
        bench_version: pipeline.score_bench_version,
        median_composite: pipeline.final_composite ?? null,
      },
    }),
    generated_at: pipeline.generated_at,
    active_bench_version: board.active_bench_version,
    desired_bench_version: board.desired_bench_version,
    leaderboard: entry,
  })
}

type BenchVersionSelection = {
  selected_bench_version: number
  selected_bench_version_source: 'requested' | 'active'
}

/** Accepted score rows that share one bench version, in ledger order. */
type BenchVersionGroup<Row> = { benchVersion: number | null; rows: Array<Row> }

/**
 * Split accepted score rows by the bench version each was graded under.
 *
 * Legacy (null-version) rows first, then ascending versions, so a reader sees
 * version-over-version movement. Every row lands in exactly one group, in the
 * order the ledger published it: nothing is dropped or merged.
 */
function groupScoresByBenchVersion<Row extends { bench_version: number | null }>(
  rows: ReadonlyArray<Row>,
): Array<BenchVersionGroup<Row>> {
  const groups = new Map<number | null, Array<Row>>()
  for (const row of rows) {
    const group = groups.get(row.bench_version) ?? []
    group.push(row)
    groups.set(row.bench_version, group)
  }
  return [...groups.keys()]
    .sort((left, right) => {
      if (left === null) return -1
      if (right === null) return 1
      return left - right
    })
    .map((benchVersion) => ({ benchVersion, rows: groups.get(benchVersion)! }))
}

/** The one per-version aggregate the ledger itself published, if any. */
type LedgerVersionAggregate = {
  bench_version: number | null
  median_composite: number | null
}

/**
 * The median of one bench version's accepted rows, and where it came from.
 *
 * Platform's own number is used only when Platform scoped it to exactly this
 * version. Otherwise the median is computed here over this version's rows and
 * labeled a statistic, and below quorum there is no aggregate at all: a median
 * of one or two scores is not what any version finalizes on.
 */
function benchVersionMedian(
  rows: ReadonlyArray<{ composite: number }>,
  benchVersion: number | null,
  quorum: number,
  ledger: LedgerVersionAggregate | null,
) {
  if (
    ledger !== null &&
    ledger.bench_version !== null &&
    ledger.bench_version === benchVersion &&
    ledger.median_composite !== null
  ) {
    return {
      median_composite: ledger.median_composite,
      median_composite_authority: 'platform_ledger' as const,
    }
  }
  if (rows.length < quorum) {
    return { median_composite: null, median_composite_authority: null }
  }
  return {
    median_composite: median(rows.map((row) => row.composite)),
    median_composite_authority: 'per_benchmark_statistic' as const,
  }
}

/**
 * Report one selected bench version and keep every other version apart.
 *
 * Composites from different bench versions measure different benchmarks, so
 * the selected version's count and median come from its rows alone and every
 * other version's rows stay whole in their own group (SN-348: a v12-finalized
 * agent re-scored at v13 used to read as one pooled six-score median).
 */
function splitScoresByBenchVersion<
  Row extends { bench_version: number | null; composite: number },
>({
  rows,
  selected,
  quorum,
  ledger,
}: {
  rows: ReadonlyArray<Row>
  selected: number
  quorum: number
  ledger: LedgerVersionAggregate | null
}) {
  const groups = groupScoresByBenchVersion(rows)
  const selectedRows = groups.find((group) => group.benchVersion === selected)?.rows ?? []
  return {
    score_count: selectedRows.length,
    total_score_count: rows.length,
    selected_quorum_reached: selectedRows.length >= quorum,
    ...benchVersionMedian(selectedRows, selected, quorum, ledger),
    scores: selectedRows,
    other_bench_versions: groups
      .filter((group) => group.benchVersion !== selected)
      .map((group) => ({
        bench_version: group.benchVersion,
        score_count: group.rows.length,
        quorum_reached: group.rows.length >= quorum,
        ...benchVersionMedian(group.rows, group.benchVersion, quorum, ledger),
        scores: group.rows,
      })),
  }
}

export async function fetchAgentScores(rawInput: unknown) {
  const input = agentScoresInputSchema.parse(rawInput)
  // The authoritative board also resolves hotkeys and carries the agent's
  // current rank/eligibility context, so one snapshot serves both purposes.
  const board = await fetchLeaderboardSnapshot()
  const { agentId, entry } = resolveBoardAgent(board, input)
  const selection: BenchVersionSelection =
    input.benchVersion === undefined
      ? {
          selected_bench_version: board.active_bench_version,
          selected_bench_version_source: 'active',
        }
      : {
          selected_bench_version: input.benchVersion,
          selected_bench_version_source: 'requested',
        }
  const scores = await fetchSettledAgentScores(agentId)
  if (scores === null) {
    return provisionalAgentScores({
      pipeline: await fetchPublicSubmissionPipeline(agentId),
      board,
      entry,
      selection,
    })
  }
  const {
    bench_version: ledgerBenchVersion,
    median_composite: ledgerMedian,
    scores: rows,
    ...record
  } = scores
  return agentScoresDetailSchema.parse({
    ...record,
    finalized: true,
    ...selection,
    ...splitScoresByBenchVersion({
      rows,
      selected: selection.selected_bench_version,
      quorum: record.quorum,
      // A Platform that predates SN-348 names no version for its aggregate
      // because it pooled them all; that number is never reused.
      ledger:
        ledgerBenchVersion === undefined
          ? null
          : { bench_version: ledgerBenchVersion, median_composite: ledgerMedian },
    }),
    active_bench_version: board.active_bench_version,
    desired_bench_version: board.desired_bench_version,
    leaderboard: entry,
  })
}

export async function fetchContinualRetestDiagnostic(rawInput: unknown) {
  const { agentId } = continualRetestDiagnosticInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/agents/${encodeURIComponent(agentId)}/continual-retest-diagnostic`,
  )
  return continualRetestDiagnosticSchema.parse(payload)
}

/**
 * Resolve one hotkey or coldkey to the miner footprint its payment records
 * imply, with each linked hotkey's current leaderboard standing.
 *
 * Two sources, deliberately kept apart. The linkage comes from the platform's
 * admin endpoint over `evaluation_payments` — moderation metadata that the
 * platform never publishes on the public scoring wire, and Backroom does not
 * change that. The standings come from the same credential-free public ledger
 * every other score tool reads, joined here by hotkey. Composing in Backroom
 * keeps the admin endpoint off the chain-cached metagraph and keeps coldkeys
 * out of any public response.
 */
export async function fetchOwnerFootprint(rawInput: unknown) {
  const input = ownerFootprintLookupInputSchema.parse(rawInput)
  const query = new URLSearchParams({
    depth: String(input.depth),
    agents_per_hotkey: String(input.agentsPerHotkey),
  })
  const payload = await platformAdminRequest(
    `/api/v1/admin/miner-owners/${encodeURIComponent(input.key)}?${query.toString()}`,
  )
  const footprint = ownerFootprintSchema.parse(payload)

  // One board snapshot serves every linked hotkey; the leaderboard is already
  // one best submission per miner, so a hotkey has at most one row. Names
  // come from the admin projection so reserved-handle collisions stay readable.
  const board = await fetchLeaderboardSnapshot()
  const standings = new Map(
    board.entries.map((entry) => [entry.miner_hotkey, entry] as const),
  )
  const hotkeys = footprint.hotkeys.map((hotkey) => ({
    ...hotkey,
    leaderboard: standings.get(hotkey.miner_hotkey) ?? null,
  }))

  return ownerFootprintDetailSchema.parse({
    ...footprint,
    hotkeys,
    active_bench_version: board.active_bench_version,
    desired_bench_version: board.desired_bench_version,
    leaderboard_generated_at: board.generated_at,
    ranked_hotkey_count: hotkeys.filter((hotkey) => hotkey.leaderboard !== null)
      .length,
  })
}

function median(values: Array<number>) {
  const sorted = [...values].sort((left, right) => left - right)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 === 1
    ? sorted[middle]!
    : (sorted[middle - 1]! + sorted[middle]!) / 2
}

export async function fetchAgentScoreHistory(rawInput: unknown) {
  const input = agentScoresLookupInputSchema.parse(rawInput)
  let agentId = input.agentId
  if (!agentId) {
    agentId = resolveBoardAgent(await fetchLeaderboardSnapshot(), input).agentId
  }
  const settled = await fetchSettledAgentScores(agentId)
  if (settled === null) {
    // Version-over-version deltas need settled medians, and the pre-quorum
    // surface publishes neither a bench-version median nor the validator
    // identities this groups by. Say which of the two states this is instead of
    // re-raising a 404 that reads the same for a bad agent id.
    const pipeline = await fetchPublicSubmissionPipeline(agentId)
    throw new Error(
      `Agent ${agentId} has no settled score history: it is '${pipeline.status}' ` +
        `with ${pipeline.score_count} of ${pipeline.quorum} accepted scores on ` +
        `bench version ${pipeline.score_bench_version}. Call get_agent_scores ` +
        'for its provisional scores.',
    )
  }
  const record = settled

  // Legacy (null-version) scores first, then ascending bench versions, so
  // composite_delta_vs_previous reads as version-over-version movement.
  let previousMedian: number | null = null
  const versions = groupScoresByBenchVersion(record.scores).map(({ benchVersion, rows }) => {
    const composites = rows.map((row) => row.composite)
    const medianComposite = median(composites)
    const generatedAt = rows.map((row) => row.generated_at).sort()
    // Bench v13+ gate verdicts, over the rows that carry one. A mixed posture
    // across validators is reported as null rather than picking a winner.
    const gated = rows.flatMap((row) => (row.gate_evidence ? [row.gate_evidence] : []))
    const postures = new Set(gated.map((evidence) => evidence.posture ?? null))
    const shares = gated.flatMap((evidence) =>
      typeof evidence.flagged_case_share === 'number' ? [evidence.flagged_case_share] : [],
    )
    // Bench v16+ priced inference cost: the 350-case-normalised cost and the
    // factor the composite carried, over the rows that priced their run.
    const priced = gated.flatMap((evidence) =>
      evidence.priced_cost?.result === 'priced' ? [evidence.priced_cost] : [],
    )
    const pricedCosts = priced.flatMap((cost) =>
      typeof cost.normalized_cost_usd === 'number' ? [cost.normalized_cost_usd] : [],
    )
    const pricedFactors = priced.flatMap((cost) =>
      typeof cost.applied_factor_bps === 'number' ? [cost.applied_factor_bps] : [],
    )
    const version = {
      bench_version: benchVersion,
      score_count: rows.length,
      median_composite: medianComposite,
      min_composite: Math.min(...composites),
      max_composite: Math.max(...composites),
      median_tool_mean: median(rows.map((row) => row.tool_mean)),
      median_memory_mean: median(rows.map((row) => row.memory_mean)),
      first_scored_at: generatedAt[0]!,
      last_scored_at: generatedAt[generatedAt.length - 1]!,
      validators: rows.map((row) => row.validator_hotkey),
      seeds: [...new Set(rows.map((row) => row.seed))],
      composite_delta_vs_previous:
        previousMedian === null ? null : medianComposite - previousMedian,
      gate_posture: postures.size === 1 ? ([...postures][0] ?? null) : null,
      median_flagged_case_share: shares.length ? median(shares) : null,
      median_priced_cost_usd: pricedCosts.length ? median(pricedCosts) : null,
      median_priced_cost_factor_bps: pricedFactors.length ? median(pricedFactors) : null,
    }
    previousMedian = medianComposite
    return version
  })

  return agentScoreHistorySchema.parse({
    agent_id: record.agent_id,
    miner_hotkey: record.miner_hotkey,
    status: record.status,
    quorum: record.quorum,
    // Every version's rows. An SN-348 Platform scopes its own score_count to
    // one bench version, so the total is counted from the rows themselves.
    total_score_count: record.scores.length,
    versions,
    generated_at: record.generated_at,
  })
}

export async function fetchQuarantineBaselineDiff(rawInput: unknown, actor: string) {
  const input = baselineDiffInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/baseline-diff`,
    { actor },
  )
  return baselineDiffManifestSchema.parse(payload)
}

export async function fetchQuarantineBaselineDiffFile(rawInput: unknown, actor: string) {
  const input = baselineDiffFileInputSchema.parse(rawInput)
  const query = new URLSearchParams({ path: input.path })
  const payload = await platformAdminRequest(
    `/api/v1/admin/screening-submissions/${encodeURIComponent(input.agentId)}/baseline-diff/file?${query.toString()}`,
    { actor },
  )
  return baselineDiffFileDetailSchema.parse(payload)
}

export async function fetchConversationAssessments(rawInput: unknown = {}) {
  const input = conversationAssessmentInputSchema.parse(rawInput)
  if (input.assessment_id) {
    const payload = await platformAdminRequest(`/api/v1/admin/conversation-assessments/${input.assessment_id}/report`)
    return conversationReportSchema.parse(payload)
  }
  const payload = await platformAdminRequest(`/api/v1/admin/conversation-assessments?limit=${input.limit}`)
  return conversationObservationsSchema.parse(payload)
}

export async function setConversationSettings(actor: string, rawInput: unknown) {
  const input = conversationSettingsInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/conversation-assessments/settings', {
    method: 'POST', body: { ...input, actor }, actor,
  })
  return conversationObservationsSchema.parse(payload)
}

export async function authorizeConversationRetry(actor: string, rawInput: unknown) {
  const input = conversationRetryInputSchema.parse(rawInput)
  const payload = await platformAdminRequest('/api/v1/admin/conversation-assessments/authorize-retry', {
    method: 'POST', body: { ...input, actor }, actor,
  })
  return conversationObservationsSchema.parse(payload)
}

// Contributor identity and default-off CLA rollout.
export async function fetchGithubRevocationPreflight(rawInput: unknown) {
  const input = githubRevocationReadInputSchema.parse(rawInput)
  return githubRevocationControlSchema.parse(await platformAdminRequest(`/api/v1/admin/github-links/${input.linkId}`))
}

export async function revokeMinerGithubLink(actor: string, rawInput: unknown) {
  const input = githubRevocationWriteInputSchema.parse(rawInput)
  type Body = PlatformOperations['revoke_github_link_api_v1_admin_github_links__link_id__revoke_post']['requestBody']['content']['application/json']
  const body = { reason: input.reason, confirmation: input.confirmation } satisfies Body
  const outcome = await platformAdminWrite<z.infer<typeof githubRevocationControlSchema>>(`/api/v1/admin/github-links/${input.linkId}/revoke`, { actor, body }, {
    parse: (payload) => githubRevocationControlSchema.safeParse(payload).data ?? null,
    readBack: async () => {
      const control = await fetchGithubRevocationPreflight({ linkId: input.linkId })
      const audit = control.operator_revocation
      if (!control.link.revoked_at) return { state: 'absent' }
      // Platform records the stripped header actor; a revocation is terminal.
      if (audit && audit.actor === actor.trim() && audit.reason === input.reason) return { state: 'applied', value: control }
      return { state: 'superseded', detail: audit ? `The link was already revoked by ${audit.actor}` : 'The link was already unlinked by its miner' }
    },
    retryHint: 'retry with the same input.',
  })
  if (outcome.state === 'committed') return outcome.value
  throw new Error(
    `The GitHub link revocation may have committed (${outcome.reason}). Retry revoke_miner_github_link with the ` +
      'same input: an already applied revocation is returned, not repeated.',
    { cause: outcome.cause },
  )
}

export async function fetchMinerGithubLink(rawInput: unknown) {
  const input = contributorHotkeyInputSchema.parse(rawInput)
  return githubLinkStatusSchema.parse(await platformAdminRequest(`/api/v1/public/github-link/${encodeURIComponent(input.hotkey)}`))
}

export async function fetchGithubContributor(rawInput: unknown) {
  const input = githubAccountInputSchema.parse(rawInput)
  const identity = githubLinkStatusSchema.parse(await platformAdminRequest(`/api/v1/public/github-account/${input.githubUserId}`))
  if (!identity.link) return { ...identity, cla: null, cla_error: null }
  // Keep the resolved identity visible when only the consent read fails.
  try {
    return { ...identity, cla: await fetchMinerClaStatus({ hotkey: identity.link.hotkey }), cla_error: null }
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    return { ...identity, cla: null, cla_error: `Identity resolved, but reading CLA status failed: ${reason}` }
  }
}

export async function fetchMinerClaStatus(rawInput: unknown) {
  const input = contributorHotkeyInputSchema.parse(rawInput)
  return claStatusSchema.parse(await platformAdminRequest(`/api/v1/public/cla/status/${encodeURIComponent(input.hotkey)}`))
}

export async function fetchClaPolicy(rawInput: unknown = {}) {
  const input = claPolicyReadInputSchema.parse(rawInput)
  const query = new URLSearchParams({ history_limit: String(input.historyLimit), history_offset: String(input.historyOffset) })
  return claControlSchema.parse(await platformAdminRequest(`/api/v1/admin/cla/settings?${query}`))
}

/** Platform's contributor_cla.CLA_POLICY_BUSY_MESSAGE, raised before any write. */
const CLA_POLICY_BUSY_MESSAGE = 'CLA policy is busy with in-flight uploads'

function claPolicyBusy(error: PlatformAdminError) {
  return error.status === 503 && error.message.startsWith(CLA_POLICY_BUSY_MESSAGE)
}

type ClaControl = z.infer<typeof claControlSchema>
type ClaSettingsRevision = z.infer<typeof claSettingsRevisionSchema>

/** Read CLA settings revision `target` with the current policy.
 *
 * History is newest-first and starts at the current revision, so the target's
 * offset is exact while no other revision commits between reads. When one
 * does, the next page is anchored to the newer current revision.
 */
async function readClaRevision(target: number): Promise<{ policy: ClaControl; row: ClaSettingsRevision | null }> {
  let policy = await fetchClaPolicy()
  for (let anchor = 0; anchor < 3; anchor += 1) {
    const found = [policy.current, ...policy.history].find((item) => item.revision === target)
    if (found || policy.current.revision < target) return { policy, row: found ?? null }
    const page = await fetchClaPolicy({ historyLimit: 1, historyOffset: policy.current.revision - target })
    const row = [page.current, ...page.history].find((item) => item.revision === target)
    if (row) return { policy, row }
    if (page.current.revision === policy.current.revision) break
    policy = page
  }
  return { policy, row: null }
}

export async function updateClaPolicy(actor: string, rawInput: unknown) {
  const input = claPolicyWriteInputSchema.parse(rawInput)
  type Body = PlatformOperations['set_policy_api_v1_admin_cla_settings_post']['requestBody']['content']['application/json']
  const body = { expected_revision: input.expectedRevision, mode: input.mode, reason: input.reason, confirmation: input.confirmation } satisfies Body
  // The revision guard makes this write recognisable: only one revision can
  // follow expectedRevision, so its actor, mode and reason say whose it is.
  const target = input.expectedRevision + 1
  const isThisWrite = (row: ClaSettingsRevision) => row.actor === actor.trim() && row.mode === input.mode && row.reason === input.reason
  let observed: ClaControl | null = null
  const outcome = await platformAdminWrite<ClaSettingsRevision>('/api/v1/admin/cla/settings', { actor, body }, {
    parse: (payload) => claSettingsRevisionSchema.safeParse(payload).data ?? null,
    readBack: async () => {
      const read = await readClaRevision(target)
      observed = read.policy
      if (!read.row) return { state: 'absent' }
      if (isThisWrite(read.row)) return { state: 'applied', value: read.row }
      return { state: 'superseded', detail: `Revision ${target} was already written by ${read.row.actor}` }
    },
    refusedBeforeWrite: claPolicyBusy,
    retryHint: 'retry with the same expectedRevision.',
  })
  let applied: ClaSettingsRevision | null = outcome.state === 'committed' ? outcome.value : null
  const uncertain = `The CLA policy write may have committed (${outcome.state === 'unknown' ? outcome.reason : ''})`
  let policy: ClaControl | null = observed
  if (applied || !policy) {
    try {
      if (applied) {
        policy = await fetchClaPolicy()
      } else {
        // The read-back failed before it saw the policy. A later read that
        // finds this write still reports it as a commit.
        const read = await readClaRevision(target)
        policy = read.policy
        if (read.row && isThisWrite(read.row)) applied = read.row
        else if (read.row) {
          // Only one revision can follow expectedRevision, and it is not this write's.
          throw new NothingAppliedError(`Revision ${target} was already written by ${read.row.actor}, so this write cannot have applied.`)
        }
      }
    } catch (error) {
      if (error instanceof NothingAppliedError) throw error
      const status = applied ? `CLA policy revision ${applied.revision} was committed` : uncertain
      return { applied, policy: null, refresh_error: `${status}, but reading the refreshed policy failed; call get_cla_policy.` }
    }
  }
  return {
    applied,
    policy,
    refresh_error: applied
      ? null
      : `${uncertain}. Retry with the same input: once revision ${target} is visible, a retry returns it instead of failing.`,
  }
}

export async function publishClaVersion(actor: string, rawInput: unknown) {
  const input = claPublishInputSchema.parse(rawInput)
  type Body = PlatformOperations['publish_api_v1_admin_cla_versions_post']['requestBody']['content']['application/json']
  const body = { version: input.version, sha256: input.sha256, text: input.text, effective_at: input.effectiveAt,
    reason: input.reason, confirmation: input.confirmation } satisfies Body
  const outcome = await platformAdminWrite<z.infer<typeof claVersionSchema>>('/api/v1/admin/cla/versions', { actor, body }, {
    parse: (payload) => claVersionSchema.safeParse(payload).data ?? null,
    readBack: async () => {
      // Versions are immutable: a row with this digest and date is this write.
      const existing = await readPublishedClaVersion(input.version)
      if (!existing) return { state: 'absent' }
      if (existing.sha256 === input.sha256 && Date.parse(existing.effective_at) === Date.parse(input.effectiveAt)) {
        return { state: 'applied', value: existing }
      }
      return { state: 'superseded', detail: `CLA version ${input.version} is already published with a different digest or effective date` }
    },
    refusedBeforeWrite: claPolicyBusy,
    retryHint: 'retry with the same input.',
  })
  if (outcome.state === 'committed') return outcome.value
  throw new Error(
    `The CLA version ${input.version} publish may have committed (${outcome.reason}). Retry publish_cla_version with ` +
      'the same input: an already committed publication is returned, not duplicated.',
    { cause: outcome.cause },
  )
}

async function readPublishedClaVersion(version: number) {
  try {
    return claVersionSchema.parse(await platformAdminRequest(`/api/v1/public/cla/versions/${version}`))
  } catch (error) {
    if (error instanceof PlatformAdminError && error.status === 404) return null
    throw error
  }
}

import {
  airdropExecuteInputSchema, airdropExecuteResultSchema, airdropPreviewInputSchema, airdropPreviewSchema,
  airdropRunListInputSchema, airdropRunListSchema, airdropRunReportSchema,
} from '../lib/airdrop-runs.schemas'

/**
 * SN118 airdrop runs (SN-490). Preview never writes or moves anything; the
 * signed-in operator is the Platform audit actor on every call.
 */
export async function previewAirdrop(rawInput: unknown, actor: string) {
  const body = airdropPreviewInputSchema.parse(rawInput)
  return airdropPreviewSchema.parse(await platformAdminRequest('/api/v1/admin/airdrops/preview', {
    method: 'POST', body, actor,
  }))
}

/**
 * Execute is a dry run unless `dry_run: false` is passed with the preview's
 * digest and exact phrase. Platform re-derives the preview before recording
 * anything and resumes, never repeats, a run named by the same key. Settling
 * a full run can take a while, so the deadline is longer than a read's; a
 * timeout is resolved by retrying with the same key, never a new one.
 */
export async function executeAirdrop(rawInput: unknown, actor: string) {
  const body = airdropExecuteInputSchema.parse(rawInput)
  return airdropExecuteResultSchema.parse(await platformAdminRequest('/api/v1/admin/airdrops/execute', {
    method: 'POST', body, actor, timeoutMs: body.dry_run ? undefined : 120_000,
  }))
}

export async function fetchAirdropRuns(rawInput: unknown = {}) {
  const input = airdropRunListInputSchema.parse(rawInput)
  const params = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  if (input.idempotency_key) params.set('idempotency_key', input.idempotency_key)
  if (input.asset) params.set('asset', input.asset)
  if (input.mode) params.set('mode', input.mode)
  return airdropRunListSchema.parse(await platformAdminRequest(`/api/v1/admin/airdrops?${params}`, {
    retries: 1,
  }))
}

export async function fetchAirdropRun(runId: string) {
  const id = z.string().uuid().parse(runId)
  return airdropRunReportSchema.parse(await platformAdminRequest(`/api/v1/admin/airdrops/${id}`, {
    retries: 1,
  }))
}
