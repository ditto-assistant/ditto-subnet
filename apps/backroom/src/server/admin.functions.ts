import { createServerFn } from '@tanstack/react-start'
import { setResponseHeader } from '@tanstack/react-start/server'
import { z } from 'zod'
import { overdueQueueClocks } from '../lib/review-queue-slo'
import {
  screeningSubmissionFiltersSchema,
  startBenchmarkRolloutInputSchema,
  supersedeBenchmarkRolloutInputSchema,
  selectActiveBenchmarkInputSchema,
  quarantineContextInputSchema,
  ownerAttestationLookupInputSchema,
  openAthReviewInputSchema,
  listCopyReviewsInputSchema,
  releaseValidatorAssignmentInputSchema,
  retryValidationInputSchema,
  reinstateValidationInputSchema,
  withdrawValidationInputSchema,
  benchmarkContractRefreshLookupInputSchema,
  refreshBenchmarkContractInputSchema,
  screenedImageRebuildLookupInputSchema,
  rebuildScreenedImageInputSchema,
  benchmarkContractMigrationLookupInputSchema,
  migrateBenchmarkContractInputSchema,
  validationRetryLookupInputSchema,
  resolveCopyReviewInputSchema,
  resolveScreeningQuarantineInputSchema,
  resolveScreeningDisputeInputSchema,
  screeningQuarantineBatchContextInputSchema,
  screeningQuarantineBatchExecuteInputSchema,
  screeningQuarantineBatchPreviewInputSchema,
  screeningArtifactInputSchema,
  baselineDiffFileInputSchema,
  baselineDiffInputSchema,
  sourceDiffFileInputSchema,
  sourceDiffInputSchema,
  sourceExcerptInputSchema,
  sourceListingInputSchema,
  scoreOutlierFiltersSchema,
  v9ContractRetestFiltersSchema,
  queueValidatorScoreRetestsInputSchema,
  replaceValidatorScoreInputSchema,
  releaseValidatorScoreRetestInputSchema,
  applyScreenerReviewSettingsInputSchema,
  updateArtifactReleaseSettingsInputSchema,
  updateSubmissionSettingsInputSchema,
  setBurnSettingsInputSchema,
  setContinualRetestSettingsInputSchema,
  setInferenceConcurrencySettingsInputSchema,
  setValidatorSlotSettingsInputSchema,
  setValidatorIssuancePauseInputSchema,
  setScoringLeaseSettingsInputSchema,
  inferenceRouteCalibrationInputSchema,
  inferenceRoutingPolicyInputSchema,
  setConfirmationBundleSettingsInputSchema,
  setScreenerProviderSettingsInputSchema,
  setScreenerNodeChannelSettingsInputSchema,
  retryTrustedImageBuildInputSchema,
  confirmationBundleListInputSchema,
  confirmationBundleDetailInputSchema,
  authorizeConfirmationBundleRetestInputSchema,
  batchRetryValidationInputSchema,
  listStuckSubmissionsInputSchema,
  validatorAssignmentListInputSchema,
} from '../lib/admin.schemas'
import {
  startBenchmarkRollout as startBenchmarkRolloutService,
  supersedeBenchmarkRollout as supersedeBenchmarkRolloutService,
  selectActiveBenchmark as selectActiveBenchmarkService,
  fetchBenchmarkRolloutControl,
  fetchCopyReviews,
  fetchSourceReviewQueueSlo,
  fetchAthReviewQueueSlo,
  fetchCopyReviewSourceDiff,
  fetchCopyReviewSourceDiffFile,
  fetchMinerFeeCsv,
  fetchMinerFeeSummary,
  fetchSubmissionDepositAddressControl,
  fetchQuarantineBaselineDiff,
  fetchQuarantineBaselineDiffFile,
  fetchQuarantineSourceExcerpt,
  fetchQuarantineSourceFiles,
  fetchOwnerAttestations,
  fetchScreeningQuarantineContext,
  fetchScreeningQuarantineContexts,
  fetchScreeningQuarantines,
  fetchScreeningDisputes,
  fetchScreeningSubmissions,
  fetchScreeningArtifact,
  fetchValidatorAssignments,
  executeScreeningQuarantineBatch,
  openAthReview as openAthReviewService,
  previewScreeningQuarantineBatch,
  resolveCopyReview,
  resolveScreeningQuarantine,
  resolveScreeningDispute,
  releaseValidatorAssignment,
  fetchValidationRetry,
  retryValidation,
  reinstateValidation,
  withdrawValidation,
  fetchBenchmarkContractRefresh,
  refreshBenchmarkContract,
  fetchScreenedImageRebuild,
  rebuildScreenedImage as rebuildScreenedImageService,
  fetchBenchmarkContractMigration,
  migrateBenchmarkContract,
  fetchScoreOutliers,
  fetchV9ContractRetests,
  queueValidatorScoreRetests as queueValidatorScoreRetestsService,
  replaceValidatorScore,
  releaseValidatorScoreRetest,
  fetchScreenerReviewControl,
  fetchScreenerCapacity,
  readScreeningInfraRetries,
  retryTrustedImageBuild as retryTrustedImageBuildService,
  updateScreenerProviderSettings as updateScreenerProviderSettingsService,
  updateScreenerNodeChannelSettings as updateScreenerNodeChannelSettingsService,
  applyScreenerReviewSettings as applyScreenerReviewSettingsService,
  fetchArtifactReleaseControl,
  fetchInferenceRoutes,
  calibrateInferenceRoute as calibrateInferenceRouteService,
  updateInferenceRoutingPolicy as updateInferenceRoutingPolicyService,
  updateArtifactReleaseSettings as updateArtifactReleaseSettingsService,
  fetchSubmissionSettingsControl,
  updateSubmissionSettings as updateSubmissionSettingsService,
  updateSubmissionDepositAddress as updateSubmissionDepositAddressService,
  fetchBurnSettings,
  setBurnSettings as setBurnSettingsService,
  fetchContinualRetestSettings,
  setContinualRetestSettings as setContinualRetestSettingsService,
  fetchInferenceConcurrencySettings,
  fetchValidatorSlotSettings,
  fetchValidatorFleet,
  setInferenceConcurrencySettings as setInferenceConcurrencySettingsService,
  setValidatorSlotSettings as setValidatorSlotSettingsService,
  setValidatorIssuancePause as setValidatorIssuancePauseService,
  fetchScoringLeaseSettings,
  setScoringLeaseSettings as setScoringLeaseSettingsService,
  fetchConfirmationBundleSettings,
  setConfirmationBundleSettings as setConfirmationBundleSettingsService,
  fetchConfirmationBundles,
  fetchConfirmationBundle,
  authorizeConfirmationBundleRetest as authorizeConfirmationBundleRetestService,
  batchRetryValidation as batchRetryValidationService,
  fetchStuckSubmissions,
} from './admin.service'
import { updateSubmissionDepositAddressInputSchema } from '../lib/submission-deposit-address'
import { setSubmissionFeeBuybackInputSchema } from '../lib/submission-fee-buyback.schemas'
import {
  getPopiEconomicsInputSchema,
  listPopiReadyToRewardInputSchema,
  mintPopiReceiptInputSchema,
  setSn118InfraCostsInputSchema,
} from '../lib/popi.schemas'
import {
  fetchPopiEconomics,
  listPopiReadyToReward as listPopiReadyToRewardService,
  mintPopiReceipt as mintPopiReceiptService,
  fetchSn118InfraCosts,
  setSn118InfraCosts as setSn118InfraCostsService,
} from './popi.service'
import {
  fetchContributionPreview,
  listContributions,
  listContributionTasks,
} from './popi-contributions.service'
import {
  fetchSubmissionFeeBuyback,
  updateSubmissionFeeBuyback as updateSubmissionFeeBuybackService,
} from './submission-fee-buyback.service'
import { authMiddleware, sameOriginMiddleware, writeAuthMiddleware } from './auth.functions'

export const listStuckSubmissions = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(listStuckSubmissionsInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchStuckSubmissions(data)
  })

export const batchRetryStuckSubmissions = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(batchRetryValidationInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return batchRetryValidationService(data, context.session.email)
  })

export const getConfirmationBundleSettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchConfirmationBundleSettings()
  })

export const updateConfirmationBundleSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setConfirmationBundleSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setConfirmationBundleSettingsService(data, context.session.email)
  })

export const listConfirmationBundles = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(confirmationBundleListInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchConfirmationBundles(data)
  })

export const getConfirmationBundle = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(confirmationBundleDetailInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchConfirmationBundle(data)
  })

export const authorizeConfirmationBundleRetest = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(authorizeConfirmationBundleRetestInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return authorizeConfirmationBundleRetestService(data, context.session.email)
  })

export const getBenchmarkRolloutControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchBenchmarkRolloutControl()
  })

export const getMinerFeeSummary = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchMinerFeeSummary()
  })

export const exportMinerFeeCsv = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchMinerFeeCsv()
  })

export const getSubmissionDepositAddressControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchSubmissionDepositAddressControl()
  })

export const setSubmissionDepositAddress = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(updateSubmissionDepositAddressInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateSubmissionDepositAddressService(context.session.email, data)
  })

export const getSubmissionFeeBuybackControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchSubmissionFeeBuyback({ historyLimit: 20, receiptLimit: 25 })
  })

export const setSubmissionFeeBuybackControl = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setSubmissionFeeBuybackInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateSubmissionFeeBuybackService(context.session.email, data)
  })

export const listInferenceRoutes = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchInferenceRoutes()
  })

export const calibrateInferenceRoute = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(inferenceRouteCalibrationInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return calibrateInferenceRouteService(context.session.email, data)
  })

export const updateInferenceRoutingPolicy = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(inferenceRoutingPolicyInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateInferenceRoutingPolicyService(context.session.email, data)
  })

export const startBenchmarkRollout = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(startBenchmarkRolloutInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return startBenchmarkRolloutService(context.session.email, data)
  })

export const supersedeBenchmarkRollout = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(supersedeBenchmarkRolloutInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return supersedeBenchmarkRolloutService(context.session.email, data)
  })

export const selectActiveBenchmark = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(selectActiveBenchmarkInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return selectActiveBenchmarkService(context.session.email, data)
  })

export const getScreenerReviewControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreenerReviewControl()
  })

export const getScreenerCapacity = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreenerCapacity()
  })

export const getScreeningInfraRetries = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return readScreeningInfraRetries()
  })

export const retryTrustedImageBuild = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(retryTrustedImageBuildInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return retryTrustedImageBuildService(data, context.session.email)
  })

export const updateScreenerProviderSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setScreenerProviderSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateScreenerProviderSettingsService(context.session.email, data)
  })

export const updateScreenerNodeChannelSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setScreenerNodeChannelSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateScreenerNodeChannelSettingsService(context.session.email, data)
  })

export const getArtifactReleaseControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchArtifactReleaseControl()
  })

export const setArtifactReleaseSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(updateArtifactReleaseSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateArtifactReleaseSettingsService(context.session.email, data)
  })

export const getSubmissionSettingsControl = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchSubmissionSettingsControl()
  })

export const setSubmissionSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(updateSubmissionSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return updateSubmissionSettingsService(context.session.email, data)
  })

export const getBurnSettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchBurnSettings()
  })

export const updateBurnSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setBurnSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setBurnSettingsService(data, context.session.email)
  })

export const getContinualRetestSettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchContinualRetestSettings()
  })

export const updateContinualRetestSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setContinualRetestSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setContinualRetestSettingsService(data, context.session.email)
  })

export const getValidatorSlotSettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchValidatorSlotSettings()
  })

// Advisory fleet context for the slot page. Separate from the settings read so a
// slow or unavailable heartbeat view can never delay or break the control that
// caps dispatch; the service already resolves it to null instead of throwing.
export const getValidatorFleet = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchValidatorFleet()
  })

export const updateValidatorSlotSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setValidatorSlotSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setValidatorSlotSettingsService(data, context.session.email)
  })

export const updateValidatorIssuancePause = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setValidatorIssuancePauseInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setValidatorIssuancePauseService(data, context.session.email)
  })

// Scoring lease clocks (#1156). Separate from the slot policy read so either
// board can load on its own on the validator-slots page.
export const getScoringLeaseSettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScoringLeaseSettings()
  })

export const updateScoringLeaseSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setScoringLeaseSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setScoringLeaseSettingsService(data, context.session.email)
  })

export const getInferenceConcurrencySettings = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchInferenceConcurrencySettings()
  })

export const updateInferenceConcurrencySettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setInferenceConcurrencySettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setInferenceConcurrencySettingsService(data, context.session.email)
  })

export const updateScreenerReviewSettings = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(applyScreenerReviewSettingsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return applyScreenerReviewSettingsService(context.session.email, data)
  })

export const listScreeningQuarantines = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(
    z.object({
      status: z.enum(['active', 'resolved', 'all']),
      sort: z.enum(['oldest', 'newest']).default('oldest'),
    }),
  )
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreeningQuarantines(data.status, 200, 0, data.sort)
  })

export const decideScreeningQuarantine = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(resolveScreeningQuarantineInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return resolveScreeningQuarantine(data, context.session.email)
  })

export const getScreeningQuarantineContexts = createServerFn({ method: 'POST' })
  .middleware([authMiddleware, sameOriginMiddleware])
  .validator(screeningQuarantineBatchContextInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreeningQuarantineContexts(data)
  })

export const previewScreeningQuarantineDecisions = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(screeningQuarantineBatchPreviewInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return previewScreeningQuarantineBatch(data, context.session.email)
  })

export const executeScreeningQuarantineDecisions = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(screeningQuarantineBatchExecuteInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return executeScreeningQuarantineBatch(data, context.session.email)
  })

export const listScreeningDisputes = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(
    z.object({
      status: z.enum(['pending', 'resolved', 'all']),
      limit: z.number().int().min(1).max(200).default(50),
      offset: z.number().int().min(0).default(0),
    }),
  )
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreeningDisputes(data.status, data.limit, data.offset)
  })

export const decideScreeningDispute = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(resolveScreeningDisputeInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return resolveScreeningDispute(data, context.session.email)
  })

export const listCopyReviews = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(listCopyReviewsInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchCopyReviews(data.generation)
  })

// SN-499: the copy-review page shows every review clock past its SLO. A
// failed read degrades to an error string; it never blocks the review queue.
export const getReviewQueueOverdue = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(async () => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    const [ordinary, ath] = await Promise.allSettled([
      fetchSourceReviewQueueSlo(),
      fetchAthReviewQueueSlo(),
    ])
    const errors = [ordinary, ath].flatMap((read) =>
      read.status === 'rejected'
        ? [read.reason instanceof Error ? read.reason.message : String(read.reason)]
        : [],
    )
    return {
      clocks: overdueQueueClocks(
        ordinary.status === 'fulfilled' ? ordinary.value : null,
        ath.status === 'fulfilled' ? ath.value : null,
      ),
      error: errors.length > 0 ? errors.join('; ') : null,
    }
  })

export const decideCopyReview = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(resolveCopyReviewInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return resolveCopyReview(data, context.session.email)
  })

export const openAthReview = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(openAthReviewInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return openAthReviewService(data, context.session.email)
  })

export const listScreeningSubmissions = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(
    screeningSubmissionFiltersSchema.extend({
      generation: z.enum(['active', 'all']).default('active'),
      limit: z.number().int().min(1).max(200).default(50),
      offset: z.number().int().min(0).default(0),
    }),
  )
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    const { generation, limit, offset, ...filters } = data
    return fetchScreeningSubmissions(limit, offset, generation, filters)
  })

export const getScreeningArtifact = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(screeningArtifactInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreeningArtifact(data, context.session.email)
  })

export const listValidatorAssignments = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(validatorAssignmentListInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchValidatorAssignments(data)
  })

export const releaseActiveValidatorAssignment = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(releaseValidatorAssignmentInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return releaseValidatorAssignment(data, context.session.email)
  })

export const getValidationRetry = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(validationRetryLookupInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchValidationRetry(data)
  })

export const retryValidationAfterInfrastructureFailure = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(retryValidationInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return retryValidation(data, context.session.email)
  })

export const withdrawFailedValidationFromQueue = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(withdrawValidationInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return withdrawValidation(data, context.session.email)
  })

export const reinstateRemovedValidationInQueue = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(reinstateValidationInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return reinstateValidation(data, context.session.email)
  })

export const listScoreOutliers = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(scoreOutlierFiltersSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScoreOutliers(data)
  })

export const listV9ContractRetests = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(v9ContractRetestFiltersSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchV9ContractRetests(data)
  })

export const requestScoreRetest = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(replaceValidatorScoreInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return replaceValidatorScore(data, context.session.email)
  })

export const queueValidatorScoreRetests = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(queueValidatorScoreRetestsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return queueValidatorScoreRetestsService(data, context.session.email)
  })

export const releaseScoreRetestTicket = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(releaseValidatorScoreRetestInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return releaseValidatorScoreRetest(data, context.session.email)
  })

export const getBenchmarkContractRefresh = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(benchmarkContractRefreshLookupInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchBenchmarkContractRefresh(data)
  })

export const rebuildBenchmarkContract = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(refreshBenchmarkContractInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return refreshBenchmarkContract(data, context.session.email)
  })

export const getScreenedImageRebuild = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(screenedImageRebuildLookupInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreenedImageRebuild(data)
  })

export const rebuildScreenedImage = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(rebuildScreenedImageInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return rebuildScreenedImageService(data, context.session.email)
  })

export const getBenchmarkContractMigration = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(benchmarkContractMigrationLookupInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchBenchmarkContractMigration(data)
  })

export const migrateZeroScoreBenchmarkContract = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(migrateBenchmarkContractInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return migrateBenchmarkContract(data, context.session.email)
  })

export const getScreeningQuarantineContext = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(quarantineContextInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchScreeningQuarantineContext(data)
  })

// Signed owner links are identity metadata, not miner source: the ordinary
// read session is enough, exactly as it is for the rest of the review context.
export const getOwnerAttestations = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(ownerAttestationLookupInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchOwnerAttestations(data)
  })

// Source listings and excerpts expose miner source, so like artifact
// downloads they require write access and are audited with the operator.
export const listScreeningSourceFiles = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(sourceListingInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchQuarantineSourceFiles(data, context.session.email)
  })

export const readScreeningSourceFile = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(sourceExcerptInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchQuarantineSourceExcerpt(data, context.session.email)
  })

// Copy-review diffs surface miner source across two submissions, so like the
// source listings above they need write access and are audited with the operator.
export const getCopyReviewSourceDiff = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(sourceDiffInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchCopyReviewSourceDiff(data, context.session.email)
  })

export const getCopyReviewSourceDiffFile = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(sourceDiffFileInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchCopyReviewSourceDiffFile(data, context.session.email)
  })

// Baseline diffs render miner source against the starter kit, so they carry the
// same write-access requirement and operator audit as every other source read.
export const getScreeningBaselineDiff = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(baselineDiffInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchQuarantineBaselineDiff(data, context.session.email)
  })

export const readScreeningBaselineDiffFile = createServerFn({ method: 'GET' })
  .middleware([writeAuthMiddleware])
  .validator(baselineDiffFileInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchQuarantineBaselineDiffFile(data, context.session.email)
  })

export const listPopiReadyToReward = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(listPopiReadyToRewardInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return listPopiReadyToRewardService(data)
  })

export const mintPopiReceipt = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(mintPopiReceiptInputSchema)
  .handler(async ({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    const receipt = await mintPopiReceiptService(data, context.session.email)
    return { receipt_id: String(receipt.receipt_id) }
  })

export const getPopiEconomics = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .validator(getPopiEconomicsInputSchema)
  .handler(({ data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchPopiEconomics(data)
  })

export const getPopiContributions = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(async () => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    const [preview, contributions, tasks] = await Promise.all([
      fetchContributionPreview(),
      listContributions({ limit: 200 }),
      listContributionTasks({ limit: 200 }),
    ])
    return { preview, contributions, tasks }
  })

export const getSn118InfraCosts = createServerFn({ method: 'GET' })
  .middleware([authMiddleware])
  .handler(() => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return fetchSn118InfraCosts()
  })

export const updateSn118InfraCosts = createServerFn({ method: 'POST' })
  .middleware([writeAuthMiddleware, sameOriginMiddleware])
  .validator(setSn118InfraCostsInputSchema)
  .handler(({ context, data }) => {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
    return setSn118InfraCostsService(data, context.session.email)
  })
