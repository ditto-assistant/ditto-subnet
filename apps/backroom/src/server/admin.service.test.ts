import { fetchMinerGithubLink, fetchGithubContributor, fetchClaPolicy, updateClaPolicy, publishClaVersion, fetchGithubRevocationPreflight, revokeMinerGithubLink } from './admin.service'
import { contributorFixture, claStatusFixture, claControlFixture, claShadowRevisionFixture, claVersionFixture, githubRevocationFixture, revokedGithubFixture } from './contributor.test-fixtures'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  admitStrandedSubmissionInputSchema,
  strandedAdmissionConfirmation,
} from '../lib/benchmark-era-stranded.schemas'
import {
  startBenchmarkRollout,
  expandBenchmarkRollout,
  supersedeBenchmarkRollout,
  selectActiveBenchmark,
  fetchAthReview,
  fetchAthPrecedents,
  fetchBenchmarkRolloutControl,
  fetchCopyReviews,
  fetchBenchmarkContractRefresh,
  fetchScreenedImageRebuild,
  fetchBenchmarkContractMigration,
  fetchScreeningFailureDiagnostic,
  fetchAdjudicationAttempts,
  fetchScreeningVerificationReadiness,
  fetchScreeningSubmission,
  fetchScreeningSubmissions,
  fetchScreeningFailureSummary,
  fetchL2ReportCanaryPreflight,
  scheduleL2ReportCanary,
  fetchOwnerAttestations,
  fetchScreeningDisputes,
  fetchValidatorAssignments,
  fetchValidationRetry,
  fetchValidatorScoreReplacement,
  invalidateCopyReviewsCache,
  openAthReview,
  resolveCopyReview,
  retryValidation,
  withdrawValidation,
  evictValidation,
  reinstateValidation,
  fetchLeaseRevocations,
  replaceValidatorScore,
  fetchScoreOutliers,
  fetchV9ContractRetests,
  releaseValidatorScoreRetest,
  queueValidatorScoreRetests,
  refreshBenchmarkContract,
  rebuildScreenedImage,
  migrateBenchmarkContract,
  fetchInferenceRoutes,
  calibrateInferenceRoute,
  updateInferenceRoutingPolicy,
  fetchArtifactReleaseControl,
  updateArtifactReleaseSettings,
  fetchSubmissionSettingsControl,
  fetchCompetitionSubmissionTerms,
  fetchReadmissions,
  updateSubmissionSettings,
  fetchHotkeyBan,
  fetchHotkeyBans,
  unbanHotkey,
  fetchSubmissionDepositAddressControl,
  updateSubmissionDepositAddress,
  fetchBurnSettings,
  setBurnSettings,
  fetchCleanBoardSettings,
  setCleanBoardSettings,
  fetchContinualRetestSettings,
  setContinualRetestSettings,
  fetchQueuePolicySettings,
  setQueuePolicySettings,
  fetchScreenerPolicyActivation,
  fetchValidatorSlotSettings,
  setValidatorSlotSettings,
  setValidatorIssuancePause,
  setScoringLeaseSettings,
  fetchValidatorFleet,
  fetchValidatorFleetObservability,
  fetchAgentScores,
  fetchContinualRetestDiagnostic,
  fetchAgentScoreHistory,
  fetchScoreLeaderboard,
  fetchOwnerFootprint,
  authorizeConfirmationBundleRetest,
  fetchConfirmationBundle,
  fetchConfirmationBundles,
  fetchConfirmationBundleSettings,
  fetchConfirmationLaneDiagnosis,
  setConfirmationBundleSettings,
} from './admin.service'
import { deriveRequestId } from '../lib/idempotency'
import {
  submissionSettingsConfirmation,
  updateSubmissionSettingsInputSchema,
} from '../lib/admin.schemas'

const originalToken = process.env.DITTO_ADMIN_API_TOKEN
const originalBaseUrl = process.env.DITTO_PLATFORM_API_BASE_URL

const review = {
  review_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
  agent_id: '11111111-1111-4111-8111-111111111111',
  miner_hotkey: '5Miner',
  agent_name: 'held-agent',
  agent_version: 2,
  submitted_at: '2026-07-15T12:00:00Z',
  status: 'pending',
  opened_at: '2026-07-15T13:00:00Z',
  resolved_at: null,
  resolved_by: null,
  resolution: null,
  resolution_reason: null,
  original: {
    review_kind: 'copy',
    duplicate_of: '22222222-2222-4222-8222-222222222222',
    reason: 'legacy hold',
    policy_version: 1,
    fingerprint_versions: { lexical: null, structural: null, prompt: null },
    reference_provenance: 'legacy',
    backfilled: true,
  },
}

const similarity = {
  candidate_version: 2,
  reference_version: 2,
  compatible: true,
  applicable: true,
  candidate_cardinality: 100,
  reference_cardinality: 90,
  jaccard: 0.1,
  containment: 0.2,
  above_threshold: false,
  decision_role: 'trigger',
}

const comparison = {
  availability: 'available',
  bulk_eligible: true,
  algorithm_version: 'reference-aware-v2',
  lexical_fingerprint_version: 2,
  normalized_source_fingerprint_version: 'v2',
  prompt_fingerprint_version: 'p2',
  canonical_reference_revision: '959cd69',
  reference_corpus_id: '21dc06cd',
  reference_exclusion_mode: 'starter-kit-mainline-history',
  miner_exclusion_mode: 'cross-miner-only',
  same_miner_excluded: false,
  chronology_direction: 'reference-before-candidate',
  chronology_eligible: true,
  exact_byte_match: false,
  normalized_source_match: false,
  lexical: similarity,
  structural: { ...similarity, decision_role: 'advisory' },
  prompt: { ...similarity, candidate_version: 'p2', reference_version: 'p2', decision_role: 'advisory' },
  triggered: false,
  triggered_signal: null,
  current_decision: 'clear',
}

const benchmarkRollout = {
  active_version: 5,
  desired_version: 5,
  status: 'activated',
  blocked_reason: null,
  capability_bench_version: 6,
  canary_capable_validator_count: 4,
  v3_capable_validator_count: 4,
  current_hybrid_top_five: ['11111111-1111-4111-8111-111111111111'],
  qualification_converged: true,
  members: [
    {
      agent_id: '11111111-1111-4111-8111-111111111111',
      position: 1,
      score_count: 3,
      currently_top_five: true,
    },
  ],
  contracts: [
    {
      version: 5,
      minimum_screening_policy_version: 9,
      requires_screened_image: true,
      capable_validator_count: 4,
    },
    {
      version: 6,
      minimum_screening_policy_version: 9,
      requires_screened_image: true,
      capable_validator_count: 4,
    },
  ],
  available_target_versions: [6],
  active_contract_candidates: [],
}

afterEach(() => {
  vi.unstubAllGlobals()
  invalidateCopyReviewsCache()
  if (originalToken === undefined) delete process.env.DITTO_ADMIN_API_TOKEN
  else process.env.DITTO_ADMIN_API_TOKEN = originalToken
  if (originalBaseUrl === undefined) delete process.env.DITTO_PLATFORM_API_BASE_URL
  else process.env.DITTO_PLATFORM_API_BASE_URL = originalBaseUrl
})

describe('Bench v9 confirmation bundle administration', () => {
  const digest = 'a'.repeat(64)
  const timestamp = '2026-08-08T12:00:00Z'
  const bundleId = '11111111-1111-4111-8111-111111111111'
  const requestId = '22222222-2222-4222-8222-222222222222'
  const nextBundleId = '33333333-3333-4333-8333-333333333333'
  const actor = 'operator@example.com'
  const settings = {
    mode: 'shadow',
    eligibility_mode: 'rank',
    top_n: 5,
    min_base_score_micros: 950_000,
    daily_bundle_cap: 20,
    daily_dollar_cap_microusd: 2_000_000,
    per_bundle_request_cap: 500,
    per_bundle_token_cap: 2_000_000,
    profile_revision: 'v9-confirmation-shadow-1',
    profile_checksum: digest,
    challenger_z: 1.64,
  }
  const offSettings = {
    mode: 'off',
    eligibility_mode: 'rank',
    top_n: 5,
    min_base_score_micros: 950_000,
    daily_bundle_cap: 0,
    daily_dollar_cap_microusd: 0,
    per_bundle_request_cap: 0,
    per_bundle_token_cap: 0,
    profile_revision: null,
    profile_checksum: null,
    challenger_z: 1.64,
  }
  const revision = {
    revision: 1,
    parent_revision: 0,
    scope: '*',
    settings,
    checksum: digest,
    reason: 'measure confirmation cost before enforcement',
    actor,
    created_at: timestamp,
  }
  const settingsControl = {
    current: [revision],
    history: [revision],
    default: offSettings,
    effective: {
      revision: 1,
      scope: '*',
      settings,
      checksum: digest,
      source: 'revision',
      configured: true,
      issuance_active: true,
      max_top_n: 10,
      max_daily_bundle_cap: 1_000,
      max_daily_dollar_microusd: 2_000_000_000,
      max_bundle_request_cap: 100_000,
      max_bundle_token_cap: 100_000_000,
    },
  }
  const pendingBundle = {
    bundle_id: bundleId,
    artifact_sha256: digest,
    bench_version: 9,
    profile_revision: 'v9-confirmation-shadow-1',
    profile_checksum: digest,
    retest_generation: 0,
    generation_reason: 'initial',
    source_bundle_id: null,
    state: 'pending',
    settings_revision: 1,
    settings_checksum: digest,
    qualification_status: null,
    completion_mode: null,
    completion_ticket_id: null,
    evidence_sha256: null,
    reporter_hotkey: null,
    bundle_signature: null,
    evidence_root: null,
    verified_at: null,
    completed_at: null,
    created_at: timestamp,
    updated_at: timestamp,
    subjects: [],
    dimensions: [],
    tickets: [],
  }
  const listResponse = {
    items: [pendingBundle],
    count: 1,
    generation: 'active',
    active_bench_version: 9,
    budget: {
      utc_day: '2026-08-08',
      revision: 1,
      issued_attempts: 1,
      outstanding_reserved_microusd: 50_000,
      settled_microusd: 0,
    },
    shadow_calibration: {
      observed_from_utc_day: '2026-08-08',
      observed_through_utc_day: '2026-08-08',
      observation_days: 1,
      confirmation_profile_revision: 'v9-confirmation-shadow-1',
      confirmation_profile_checksum: digest,
      base_run_count: 4,
      measured_base_cost_microusd: 130_000,
      confirmation_bundle_count: 1,
      measured_bundle_cost_microusd: 60_000,
      completed_bundle_count: 1,
      qualified_bundle_count: 1,
      promotion_rate_bps: 10_000,
      projected_daily_spend_microusd: 580_000,
      epoch_duration_seconds: null,
      projected_epoch_spend_microusd: null,
      epoch_projection_unavailable_reason:
        'Bench v9 has no configured epoch duration; no projection was guessed.',
    },
  }

  it('reads the strict settings control from the Platform admin boundary', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(settingsControl))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchConfirmationBundleSettings()).resolves.toEqual(settingsControl)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/confirmation-bundle-settings',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('sends a complete settings revision with exact actor and confirmation, then refreshes', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(revision))
      .mockResolvedValueOnce(Response.json(settingsControl))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setConfirmationBundleSettings(
        {
          scope: '*',
          expectedRevision: 0,
          settings,
          reason: revision.reason,
          confirmation: 'APPLY V9 CONFIRMATION MODE SHADOW',
        },
        actor,
      ),
    ).resolves.toEqual(settingsControl)

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/confirmation-bundle-settings',
    )
    expect(init.headers).toEqual(
      expect.objectContaining({
        'X-Admin-Actor': actor,
        Authorization: 'Bearer secret',
      }),
    )
    expect(JSON.parse(String(init.body))).toEqual({
      scope: '*',
      expected_revision: 0,
      settings,
      reason: revision.reason,
      actor,
      confirmation: 'APPLY V9 CONFIRMATION MODE SHADOW',
    })
  })

  it('rejects a partial or misconfirmed settings write before contacting Platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setConfirmationBundleSettings(
        {
          scope: '*',
          expectedRevision: 0,
          settings: { ...settings, per_bundle_request_cap: 0 },
          reason: revision.reason,
          confirmation: 'APPLY V9 CONFIRMATION MODE SHADOW',
        },
        actor,
      ),
    ).rejects.toThrow(/per_bundle_request_cap/)
    await expect(
      setConfirmationBundleSettings(
        {
          scope: '*',
          expectedRevision: 0,
          settings,
          reason: revision.reason,
          confirmation: 'APPLY V9 CONFIRMATION MODE ENFORCE',
        },
        actor,
      ),
    ).rejects.toThrow(/confirmation must be exactly/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('lists bounded bundle state without dropping budget or integer evidence fields', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(listResponse))
    vi.stubGlobal('fetch', fetchMock)

    const parsed = await fetchConfirmationBundles({ state: 'pending', limit: 25 })
    const requestUrl = new URL((fetchMock.mock.calls[0] as [string])[0])
    expect(requestUrl.pathname).toBe('/api/v1/admin/confirmation-bundles')
    expect(requestUrl.searchParams.get('generation')).toBe('active')
    expect(requestUrl.searchParams.get('state')).toBe('pending')
    expect(requestUrl.searchParams.get('limit')).toBe('25')
    expect(requestUrl.searchParams.get('offset')).toBe('0')
    expect(parsed.budget.outstanding_reserved_microusd).toBe(50_000)
    expect(parsed.shadow_calibration.measured_base_cost_microusd).toBe(130_000)
    expect(parsed.shadow_calibration.projected_epoch_spend_microusd).toBeNull()
    expect(parsed.items[0].settings_checksum).toBe(digest)
  })

  it('forwards the explicit historical confirmation-bundle audit scope', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ ...listResponse, generation: 'all' }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await fetchConfirmationBundles({ generation: 'all' })

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/confirmation-bundles?generation=all&limit=100&offset=0',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('defaults validator assignments to the active generation and forwards the audit opt-in', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          count: 0,
          generation: 'active',
          active_bench_version: 12,
          items: [],
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          count: 0,
          generation: 'all',
          active_bench_version: 12,
          items: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await fetchValidatorAssignments()
    await fetchValidatorAssignments({ generation: 'all' })

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/validator-assignments?generation=active',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/validator-assignments?generation=all',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('diagnoses the confirmation lane without a new Platform endpoint', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn(async (url: string) => {
      const parsed = new URL(url)
      if (parsed.pathname.endsWith('/confirmation-bundle-settings')) {
        return Response.json(settingsControl)
      }
      if (parsed.pathname.endsWith('/public/validators')) {
        return Response.json({
          generated_at: timestamp,
          active_bench_version: 11,
          validators: [],
        })
      }
      return Response.json(listResponse)
    })
    vi.stubGlobal('fetch', fetchMock)

    const diagnosis = await fetchConfirmationLaneDiagnosis()
    expect(diagnosis.policy.mode).toBe('shadow')
    expect(diagnosis.counts.pending).toBe(1)
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(8)
    expect(
      fetchMock.mock.calls.some(([called]) =>
        String(called).includes('/admin/confirmation-bundle-settings'),
      ),
    ).toBe(true)
    expect(
      fetchMock.mock.calls.some(([called]) =>
        String(called).includes('/admin/confirmation-bundles?generation=active'),
      ),
    ).toBe(true)
  })

  it('reads one exact bundle id and fails closed on stale audit visibility', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(pendingBundle))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchConfirmationBundle({ bundleId })).resolves.toEqual(pendingBundle)
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      `https://platform-api.heyditto.ai/api/v1/admin/confirmation-bundles/${bundleId}`,
    )

    const { settings_checksum: _removed, ...stale } = pendingBundle
    fetchMock.mockResolvedValueOnce(Response.json(stale))
    await expect(fetchConfirmationBundle({ bundleId })).rejects.toThrow(
      /settings_checksum/,
    )
  })

  it('authorizes one generation-bound retest with idempotency, actor, and exact phrase', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const nextBundle = {
      ...pendingBundle,
      bundle_id: nextBundleId,
      retest_generation: 1,
      generation_reason: 'operator_retest',
      source_bundle_id: bundleId,
    }
    const response = {
      authorization_id: requestId,
      superseded_bundle_id: bundleId,
      bundle: nextBundle,
      replayed: false,
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(response))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      authorizeConfirmationBundleRetest(
        {
          bundleId,
          requestId,
          expectedGeneration: 0,
          reason: 'provider recovered and fresh evidence is required',
          confirmation: 'AUTHORIZE CONFIRMATION BUNDLE RETEST',
        },
        actor,
      ),
    ).resolves.toEqual(response)

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(
      `https://platform-api.heyditto.ai/api/v1/admin/confirmation-bundles/${bundleId}/authorize-retest`,
    )
    expect(init.headers).toEqual(expect.objectContaining({ 'X-Admin-Actor': actor }))
    expect(JSON.parse(String(init.body))).toEqual({
      request_id: requestId,
      expected_generation: 0,
      reason: 'provider recovered and fresh evidence is required',
      actor,
      confirmation: 'AUTHORIZE CONFIRMATION BUNDLE RETEST',
    })
  })

  it('surfaces Platform CAS refusals with the required re-read recovery', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json(
          { detail: 'confirmation generation changed concurrently' },
          { status: 409 },
        ),
      ),
    )

    await expect(
      authorizeConfirmationBundleRetest(
        {
          bundleId,
          requestId,
          expectedGeneration: 0,
          reason: 'provider recovered and fresh evidence is required',
          confirmation: 'AUTHORIZE CONFIRMATION BUNDLE RETEST',
        },
        actor,
      ),
    ).rejects.toThrow(/Nothing was applied.*get_confirmation_bundle/s)
  })
})

describe('inference route administration', () => {
  const route = {
    model: 'openai/gpt-oss-20b', provider: 'Weights & Biases',
    profile_revision: 'oss-wandb-fp8-v1', quantization: 'fp8', status: 'healthy',
    calibration_status: 'shadow', calibration_revision: 2,
    calibration_manifest_sha256: null,
    calibration_sample_count: 0, calibration_tool_accuracy: null,
    calibration_composite: null, sample_count: 10, selected_ticket_count: 4,
    exploration_ticket_count: 1, last_selected_at: null,
    ewma_tokens_per_second: 160, ewma_latency_ms: 260,
    ewma_error_rate: 0.01, ewma_timeout_rate: 0,
    prompt_price_per_token: 0.00000003, completion_price_per_token: 0.00000013,
    updated_at: '2026-07-22T00:00:00Z',
  }
  const policy = {
    model: route.model, revision: 3, enabled: false, speed_weight: 0.5, cost_weight: 0.4,
    exploration_weight: 0.1, exploration_ticket_budget: 5,
    min_tool_accuracy: 0.8, min_composite: 0.7, min_calibration_samples: 60,
    max_error_rate: 0.05, max_timeout_rate: 0.03, cooldown_seconds: 300,
    ewma_alpha: 0.2, updated_at: '2026-07-22T00:00:00Z',
  }
  const inventory = {
    routing_mode: 'adaptive', aggregate_route: null,
    policies: [policy], routes: [route], audits: [],
    provider_telemetry: [],
    relay_recovery_telemetry: {
      benchmark_relay_abort_ticket_count: 0,
      broker_recovery_exhausted_ticket_count: 0,
    },
  }

  it('reads the aggregate route inventory through the platform admin boundary', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(inventory))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchInferenceRoutes()).resolves.toEqual(inventory)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/inference-routes',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('writes reviewed calibration evidence and refreshes the route inventory', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const digest = 'ab'.repeat(32)
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ profile_revision: route.profile_revision }))
      .mockResolvedValueOnce(Response.json({
        routing_mode: 'adaptive',
        policies: [policy], routes: [{ ...route, calibration_status: 'eligible' }],
        audits: [],
      }))
    vi.stubGlobal('fetch', fetchMock)

    await calibrateInferenceRoute('operator@omniaura.ai', {
      profileRevision: route.profile_revision, model: route.model, provider: route.provider,
      expectedRevision: route.calibration_revision,
      action: 'eligible', manifestSha256: digest, toolAccuracy: 0.91,
      composite: 0.84, sampleCount: 60,
      confirmation: `ELIGIBLE INFERENCE ROUTE ${route.profile_revision}`,
    })

    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/inference-routes/oss-wandb-fp8-v1/calibration',
    )
    expect(request.headers).toMatchObject({ 'X-Admin-Actor': 'operator@omniaura.ai' })
    expect(JSON.parse(String(request.body))).toEqual({
      model: route.model, provider: route.provider, action: 'eligible',
      expected_revision: route.calibration_revision,
      manifest_sha256: digest, tool_accuracy: 0.91, composite: 0.84,
      sample_count: 60,
      confirmation: `ELIGIBLE INFERENCE ROUTE ${route.profile_revision}`,
    })
  })

  it('replaces one model policy with exact operator attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ model: route.model, enabled: true }))
      .mockResolvedValueOnce(Response.json(inventory))
    vi.stubGlobal('fetch', fetchMock)

    await updateInferenceRoutingPolicy('operator@omniaura.ai', {
      model: route.model, expectedRevision: policy.revision,
      enabled: true, speedWeight: 0.7, costWeight: 0.3,
      explorationWeight: 0, explorationTicketBudget: 5, minToolAccuracy: 0.8,
      minComposite: 0.7, minCalibrationSamples: 60, maxErrorRate: 0.05,
      maxTimeoutRate: 0.03, cooldownSeconds: 300, ewmaAlpha: 0.2,
      confirmation: `UPDATE INFERENCE POLICY ${route.model}`,
    })

    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/inference-routes/policy/openai%2Fgpt-oss-20b',
    )
    expect(request.method).toBe('PUT')
    expect(request.headers).toMatchObject({ 'X-Admin-Actor': 'operator@omniaura.ai' })
    expect(JSON.parse(String(request.body))).toMatchObject({ expected_revision: policy.revision })
  })
})

describe('screening submission admin service', () => {
  it('reads the exact L2 canary guard snapshot through Platform admin', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '11111111-1111-4111-8111-111111111111'
    const sourceAttemptId = '22222222-2222-4222-8222-222222222222'
    const snapshot = {
      authority: 'none',
      agent_id: agentId,
      source_attempt_id: sourceAttemptId,
      agent_artifact_sha256: 'a'.repeat(64),
      source_attempt_artifact_sha256: null,
      agent_status: 'evaluating',
      attempt_policy_version: 13,
      arrival_bench_version: 13,
      score_row_count: 2,
      attempt_agent_id: agentId,
      legacy_null_attempt_sha256: true,
      active_canary_id: null,
      report_only_packet_available: false,
      guards: [
        {
          guard: 'score_row_count',
          passed: false,
          current: 2,
          expected: 1,
          conflict_detail: 'canary exact-source guard changed: score_row_count',
          note: null,
        },
        {
          guard: 'attempt_artifact_sha256',
          passed: false,
          current: null,
          expected: 'a'.repeat(64),
          conflict_detail: 'canary exact-source guard changed: attempt_artifact_sha256',
          note: 'legacy attempt has no pinned artifact SHA',
        },
      ],
      guards_pass: false,
    }
    const fetchMock = vi.fn().mockImplementation(async () => Response.json(snapshot))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchL2ReportCanaryPreflight({ agentId, sourceAttemptId })).resolves.toEqual(snapshot)
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screener-l2-report-canaries/preflight/${agentId}/${sourceAttemptId}`,
      expect.objectContaining({ method: 'GET' }),
    )

    const rulingId = '33333333-3333-4333-8333-333333333333'
    await fetchL2ReportCanaryPreflight({
      agentId,
      sourceAttemptId,
      artifactSha256: 'a'.repeat(64),
      expectedAgentStatus: 'scored',
      expectedScoreCount: 0,
      historicalRulingKind: 'ath_clear',
      historicalRulingId: rulingId,
    })
    const [url] = fetchMock.mock.calls[1] as [string, RequestInit]
    const parsed = new URL(url)
    expect(parsed.pathname).toBe(
      `/api/v1/admin/screener-l2-report-canaries/preflight/${agentId}/${sourceAttemptId}`,
    )
    expect(Object.fromEntries(parsed.searchParams)).toEqual({
      artifact_sha256: 'a'.repeat(64),
      expected_agent_status: 'scored',
      expected_score_count: '0',
      historical_ruling_kind: 'ath_clear',
      historical_ruling_id: rulingId,
    })

    await expect(
      fetchL2ReportCanaryPreflight({
        agentId,
        sourceAttemptId,
        historicalRulingKind: 'ath_clear',
        historicalRulingId: rulingId,
      }),
    ).rejects.toThrow()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('keeps scheduler-matched preflight refusals for ruling and benchmark guards', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '11111111-1111-4111-8111-111111111111'
    const snapshot = {
      authority: 'none',
      agent_id: agentId,
      source_attempt_id: '22222222-2222-4222-8222-222222222222',
      agent_artifact_sha256: 'a'.repeat(64),
      source_attempt_artifact_sha256: null,
      agent_status: 'scored',
      attempt_policy_version: 13,
      arrival_bench_version: null,
      score_row_count: 1,
      attempt_agent_id: agentId,
      legacy_null_attempt_sha256: true,
      active_canary_id: null,
      report_only_packet_available: false,
      guards: [
        { guard: 'ath_clear_action', passed: false, current: null, expected: null,
          conflict_detail: 'ATH clear action missing', note: null },
        { guard: 'source_object_verified', passed: null, current: null, expected: 'a'.repeat(64),
          conflict_detail: 'current source object differs from ruling', note: 'not judged' },
        { guard: 'arrival_bench_version', passed: false, current: null, expected: 13,
          conflict_detail: 'source is not benchmark v13', note: 'arrival benchmark version unavailable' },
      ],
      guards_pass: false,
    }
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => Response.json(snapshot)))

    await expect(
      fetchL2ReportCanaryPreflight({ agentId, sourceAttemptId: snapshot.source_attempt_id }),
    ).resolves.toEqual(snapshot)
    // A snapshot that claims authority is not a preflight this tool accepts.
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async () => Response.json({ ...snapshot, authority: 'granted' })),
    )
    await expect(
      fetchL2ReportCanaryPreflight({ agentId, sourceAttemptId: snapshot.source_attempt_id }),
    ).rejects.toThrow()
  })

  it('forwards an optional canary review posture pin and keeps it in the view', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const input = {
      requestId: '44444444-4444-4444-8444-444444444444',
      agentId: '11111111-1111-4111-8111-111111111111',
      sourceAttemptId: '22222222-2222-4222-8222-222222222222',
      artifactSha256: 'a'.repeat(64),
      expectedAgentStatus: 'rejected',
      expectedScoreCount: 0,
      targetNodeId: 'subnet-screener-1',
      reviewLabel: 'known_reject',
      confirmation: 'QUEUE REPORT ONLY L2 CANARY',
    }
    const view = {
      canary_id: '33333333-3333-4333-8333-333333333333',
      request_id: input.requestId,
      agent_id: input.agentId,
      source_attempt_id: input.sourceAttemptId,
      artifact_sha256: input.artifactSha256,
      target_node_id: input.targetNodeId,
      expected_agent_status: 'rejected',
      expected_score_count: 0,
      review_label: 'known_reject',
      run_mode: 'source_only',
      review_settings_revision: 141,
      review_settings_scope: 'l2-report-canary-ctl137',
      review_settings_checksum: 'c'.repeat(64),
      settings_revision: 141,
      settings_checksum: 'c'.repeat(64),
      status: 'leased',
      claimed_instance_id: 'subnet-screener-1-worker-1',
      lease_expires_at: '2026-09-29T02:00:00Z',
      report: null,
      error_code: null,
      created_at: '2026-09-29T00:00:00Z',
      completed_at: null,
    }
    const fetchMock = vi.fn().mockImplementation(async () => Response.json(view))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      scheduleL2ReportCanary({ ...input, reviewSettingsRevision: 141 }, 'operator@omniaura.ai'),
    ).resolves.toMatchObject({
      review_settings_revision: 141,
      review_settings_scope: 'l2-report-canary-ctl137',
      settings_revision: 141,
    })
    const [pinnedUrl, pinned] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(pinnedUrl).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/screener-l2-report-canaries/pinned',
    )
    expect(JSON.parse(String(pinned.body))).toMatchObject({ review_settings_revision: 141 })

    // Omitting the pin keeps today's route and request shape: node posture.
    await scheduleL2ReportCanary(input, 'operator@omniaura.ai')
    const [unpinnedUrl, unpinned] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(unpinnedUrl).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/screener-l2-report-canaries',
    )
    expect(JSON.parse(String(unpinned.body))).not.toHaveProperty('review_settings_revision')

    await expect(
      scheduleL2ReportCanary({ ...input, reviewSettingsRevision: 0 }, 'operator@omniaura.ai'),
    ).rejects.toThrow()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it.each([
    [405, 'Method Not Allowed'],
    [404, 'Not Found'],
  ])('refuses a pin that an older Platform cannot bind (%i), without queueing', async (status, message) => {
    // A Platform build that predates pins has no /pinned route. It answers
    // 405 or 404 before any handler runs, so nothing is queued; Backroom must
    // say so and must not fall back to the plain route, which would drop the
    // pin. The current route never answers 404 itself.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const input = {
      requestId: '44444444-4444-4444-8444-444444444444',
      agentId: '11111111-1111-4111-8111-111111111111',
      sourceAttemptId: '22222222-2222-4222-8222-222222222222',
      artifactSha256: 'a'.repeat(64),
      expectedAgentStatus: 'rejected',
      expectedScoreCount: 0,
      targetNodeId: 'subnet-screener-1',
      reviewLabel: 'known_reject',
      confirmation: 'QUEUE REPORT ONLY L2 CANARY',
    }
    const fetchMock = vi.fn().mockImplementation(async () =>
      Response.json({ error_code: 3002, message, request_id: 'r' }, { status }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      scheduleL2ReportCanary({ ...input, reviewSettingsRevision: 141 }, 'operator@omniaura.ai'),
    ).rejects.toThrow(/does not support canary review settings pins yet, so nothing was queued/)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/screener-l2-report-canaries/pinned',
    )

    // The same status on the plain route is not a missing pin capability.
    await expect(scheduleL2ReportCanary(input, 'operator@omniaura.ai')).rejects.toThrow(
      message,
    )
  })

  it('forwards explicit pagination for screening history and disputes', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          items: [],
          count: 294,
          generation: 'active',
          active_bench_version: 12,
        }),
      )
      .mockResolvedValueOnce(Response.json({ items: [], count: 73 }))
      .mockResolvedValueOnce(
        Response.json({
          generated_at: '2026-08-19T14:00:00Z',
          generation: 'all',
          active_bench_version: 12,
          screening: 1,
          screening_failed: 2,
          groups: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await fetchScreeningSubmissions(50, 100)
    await fetchScreeningDisputes('pending', 50, 50)
    await fetchScreeningFailureSummary({ generation: 'all', exampleLimit: 2 })

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/screening-submissions?generation=active&limit=50&offset=100',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/screening-disputes?status=pending&limit=50&offset=50',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      'https://platform-api.heyditto.ai/api/v1/admin/screening-failures?generation=all&example_limit=2',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('forwards the explicit all-generation audit opt-in', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        items: [],
        count: 294,
        generation: 'all',
        active_bench_version: 12,
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await fetchScreeningSubmissions(25, 0, 'all')

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/screening-submissions?generation=all&limit=25&offset=0',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('forwards every screening-submission search filter as Platform query params', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ items: [], count: 0, generation: 'all', active_bench_version: 12 }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await fetchScreeningSubmissions(10, 20, 'all', {
      agentName: 'moonlight_v1',
      agentNamePrefix: 'moon',
      minerHotkey: '5Hot',
      minerColdkey: '5Cold',
      artifactSha256: 'AB'.repeat(32),
      agentStatus: ['scored', 'banned'],
      screeningReasonCode: ['docker-build', 'policy-network-egress'],
      submittedAfter: '2026-07-01T00:00:00Z',
      submittedBefore: '2026-08-01T00:00:00+00:00',
    })

    const [url] = fetchMock.mock.calls[0] as [string]
    expect(url).toBe(
      'https://platform-api.heyditto.ai/api/v1/admin/screening-submissions?' +
        [
          'generation=all',
          'limit=10',
          'offset=20',
          'agent_name=moonlight_v1',
          'agent_name_prefix=moon',
          'miner_hotkey=5Hot',
          'miner_coldkey=5Cold',
          `artifact_sha256=${'AB'.repeat(32)}`,
          'submitted_after=2026-07-01T00%3A00%3A00Z',
          'submitted_before=2026-08-01T00%3A00%3A00%2B00%3A00',
          'agent_status=scored',
          'agent_status=banned',
          'screening_reason_code=docker-build',
          'screening_reason_code=policy-network-egress',
        ].join('&'),
    )
  })

  it('rejects malformed screening-submission filters before calling Platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      fetchScreeningSubmissions(10, 0, 'all', { artifactSha256: 'not-hex' }),
    ).rejects.toThrow()
    await expect(
      fetchScreeningSubmissions(10, 0, 'all', { agentStatus: ['nope'] }),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('gets one exact submission without requesting artifact data', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const submission = {
      agent_id: agentId,
      miner_hotkey: '5Miner',
      agent_name: 'exact-agent',
      agent_version: 2,
      artifact_sha256: 'ab'.repeat(32),
      agent_status: 'scored',
      screening_policy_version: 9,
      screening_reason: null,
      screening_reason_code: null,
      submitted_at: '2026-07-19T12:00:00Z',
      attempts: [],
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(submission))
    vi.stubGlobal('fetch', fetchMock)

    // A platform that predates the coldkey field parses as "unknown", not as
    // a schema failure that would take the whole review surface down.
    await expect(fetchScreeningSubmission({ agentId })).resolves.toEqual({
      ...submission,
      miner_coldkey: null,
      public_status: null,
      image_builds: [],
    })
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screening-submissions/${agentId}`,
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('gets one exact screening failure diagnostic with operator attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const attemptId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    const diagnostic = {
      agent_id: agentId,
      artifact_sha256: 'ab'.repeat(32),
      agent_status: 'screening_failed',
      attempt_id: attemptId,
      policy_version: 11,
      attempt_status: 'failed',
      started_at: '2026-09-02T16:53:47Z',
      deadline: '2026-09-02T17:07:22Z',
      finished_at: '2026-09-02T16:57:22Z',
      reason: 'Screening was interrupted; manual retry required',
      reason_code: 'worker-result-processing-failed',
      private_failure_detail: 'screener error: ValidationError: malformed finding',
      private_failure_log_tail: 'source_review: ValidationError: malformed finding',
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(diagnostic))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      fetchScreeningFailureDiagnostic(
        { agentId, attemptId },
        'peyton@omniaura.ai',
      ),
    ).resolves.toEqual({
      ...diagnostic,
      l2_review_diagnostic: null,
      court_diagnostic: null,
      court_completion_receipt: null,
    })
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screening-submissions/${agentId}/attempts/${attemptId}/failure-diagnostic`,
      expect.objectContaining({
        method: 'GET',
        headers: expect.objectContaining({
          'X-Admin-Actor': 'peyton@omniaura.ai',
        }),
      }),
    )
  })

  it('reads a bounded text-free L4 cohort without filling missing success telemetry', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const item = {
      agent_id: '90cb5697-cbc1-40f4-a27e-439a7986a054',
      attempt_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      artifact_sha256: 'ab'.repeat(32),
      policy_version: 13,
      manifest_digest: 'cd'.repeat(32),
      started_at: '2026-09-23T04:00:00Z',
      finished_at: '2026-09-23T04:03:00Z',
      attempt_status: 'passed',
      adjudication_decision: 'clear',
      review_settings_revision: 4,
      review_settings_checksum: 'ef'.repeat(32),
      configured_model: 'z-ai/glm-5.3-flash',
      configured_timeout_seconds: 600,
      configured_completion_ceiling: 2400,
      observed_model: null,
      observed_provider: null,
      observed_upstream: null,
      failure_code: null,
      elapsed_ms: null,
      first_tool_call_ms: null,
      first_tool_observation: null,
      request_count: null,
      request_prompt_bytes: null,
      request_wire_bytes: null,
      request_event_count: null,
      prompt_tokens: null,
      completion_tokens: null,
    }
    const payload = { limit: 5, offset: 0, lookback_hours: 24, items: [item] }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(payload))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchAdjudicationAttempts({ limit: 5, lookbackHours: 24 })).resolves.toEqual(payload)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/screening-adjudication-attempts?limit=5&offset=0&lookback_hours=24',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('passes a sanitized court diagnostic through and drops model text', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const attemptId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    const court = {
      error_class: 'ValueError',
      failure_code: 'stream-no-tool-call',
      escalation_code: 'adjudicator-failed',
      timeout_stage: 'response',
      http_status: null,
      elapsed_ms: 42,
      prompt_tokens: 10,
      completion_tokens: 3,
      final_tool_call_returned: true,
      model: 'z-ai/glm-5.3-flash',
      provider: 'openrouter',
      request_count: 1,
      request_attempts: [{
        ordinal: 1,
        started_ms: 4,
        elapsed_ms: 38,
        stage: 'event',
        stream_requested: true,
        prompt_bytes: 923,
        http_status: 200,
        headers_ms: 8,
        first_byte_ms: 11,
        last_byte_ms: 30,
        first_event_ms: 13,
        last_event_ms: 30,
        event_count: 2,
        wire_bytes: 650,
        upstream: 'together',
      }],
    }
    const diagnostic = {
      agent_id: agentId,
      artifact_sha256: 'ab'.repeat(32),
      agent_status: 'quarantined',
      attempt_id: attemptId,
      policy_version: 13,
      attempt_status: 'quarantined',
      started_at: '2026-09-22T08:00:00Z',
      deadline: '2026-09-22T08:10:00Z',
      finished_at: '2026-09-22T08:06:00Z',
      reason: 'Submission held for anti-cheat review',
      reason_code: 'source-review-adjudication-refused',
      private_failure_detail: null,
      private_failure_log_tail: null,
      court_diagnostic: {
        ...court,
        exception: 'prompt text that must not be stored',
        request_attempts: court.request_attempts.map((attempt) => ({
          ...attempt,
          prompt: 'source text that must not be stored',
        })),
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(diagnostic)))

    await expect(
      fetchScreeningFailureDiagnostic(
        { agentId, attemptId },
        'peyton@omniaura.ai',
      ),
    ).resolves.toEqual({
      ...diagnostic,
      l2_review_diagnostic: null,
      court_diagnostic: court,
      court_completion_receipt: null,
    })
  })

  it('returns only typed successful L4 completion measurements', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const attemptId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    const receipt = {
      elapsed_ms: 4300,
      first_tool_call_ms: 2000,
      first_tool_observation: 'stream_delta',
      observed_model: 'z-ai/glm-5.3-flash',
      gateway_provider: 'openrouter',
      observed_upstream: 'together',
      request_count: 1,
      final_request_prompt_bytes: 8000,
      final_request_wire_bytes: 700,
      final_request_event_count: 4,
      prompt_tokens: 200,
      completion_tokens: 80,
    }
    const response = {
      agent_id: agentId,
      artifact_sha256: 'ab'.repeat(32),
      agent_status: 'evaluating',
      attempt_id: attemptId,
      policy_version: 13,
      attempt_status: 'passed',
      started_at: '2026-09-23T04:00:00Z',
      deadline: '2026-09-23T04:10:00Z',
      finished_at: '2026-09-23T04:00:04Z',
      reason: null,
      reason_code: 'adjudicated-source-review-clear',
      private_failure_detail: null,
      private_failure_log_tail: null,
      court_diagnostic: null,
      court_completion_receipt: {
        ...receipt,
        tool_arguments: 'source text that must not leave Platform',
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(response)))
    await expect(
      fetchScreeningFailureDiagnostic({ agentId, attemptId }, 'reviewer@example.com'),
    ).resolves.toEqual({
      ...response,
      l2_review_diagnostic: null,
      court_completion_receipt: receipt,
    })
  })

  it('reads exact v13 receipt absence without implying completed verification', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const attemptId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    const checks = Array.from({ length: 20 }, (_, index) => ({
      check_code: `check_${index}`,
      record_status: 'not_recorded',
      receipt_count: 0,
    }))
    const payload = {
      agent_id: agentId,
      artifact_sha256: 'ab'.repeat(32),
      attempt_id: attemptId,
      policy_version: 13,
      attempt_status: 'quarantined',
      verified_image_sha256s: [],
      verified_image_count: 0,
      verified_images_truncated: false,
      checks,
      private_metamorphic_applicability: 'not_recorded',
      receipts: [],
      receipt_count: 0,
      receipts_truncated: false,
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(payload))
    vi.stubGlobal('fetch', fetchMock)
    await expect(
      fetchScreeningVerificationReadiness({ agentId, attemptId }, 'peyton@omniaura.ai'),
    ).resolves.toEqual(payload)
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining(`/screening-submissions/${agentId}/attempts/${attemptId}/verification-readiness`),
      expect.objectContaining({
        headers: expect.objectContaining({ 'X-Admin-Actor': 'peyton@omniaura.ai' }),
      }),
    )
    const withPrivatePackage = {
      ...payload,
      private_package: {
        program_status: 'retired',
        registration_status: 'registered_unverified',
        prerequisites: [
          { code: 'target_artifact_commitment', status: 'mechanically_verified' },
          { code: 'protected_blueprint_bank', status: 'not_observed' },
        ],
        clear_authorized: false,
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(withPrivatePackage)))
    await expect(
      fetchScreeningVerificationReadiness({ agentId, attemptId }, 'peyton@omniaura.ai'),
    ).resolves.toEqual(withPrivatePackage)
  })

  it('passes the payment coldkey through on a submission read', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        agent_id: agentId,
        miner_hotkey: '5Miner',
        miner_coldkey: '5Cold',
        agent_name: 'exact-agent',
        agent_version: 2,
        artifact_sha256: 'ab'.repeat(32),
        agent_status: 'scored',
        screening_policy_version: 9,
        screening_reason: null,
        screening_reason_code: null,
        submitted_at: '2026-07-19T12:00:00Z',
        attempts: [],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchScreeningSubmission({ agentId })
    expect(detail.miner_coldkey).toBe('5Cold')
  })
})

describe('benchmark rollout admin service', () => {
  it('reads rollout state without issuing the start request', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(benchmarkRollout))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchBenchmarkRolloutControl()

    expect(result.status).toBe('activated')
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/benchmark-rollout',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('parses payout receipt coverage and tolerates a Platform without it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const coverage = {
      bench_version: 5,
      score_rows: 15,
      score_rows_with_receipt: 6,
      score_rows_without_receipt: 9,
      required_protocol: 37,
      fleet_supports_protocol: false,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ ...benchmarkRollout, payout_receipt_coverage: coverage }),
      )
      .mockResolvedValueOnce(Response.json(benchmarkRollout))
    vi.stubGlobal('fetch', fetchMock)

    expect((await fetchBenchmarkRolloutControl()).payout_receipt_coverage).toEqual(coverage)
    expect((await fetchBenchmarkRolloutControl()).payout_receipt_coverage).toBeNull()
  })

  it('retries a transient status timeout once instead of failing the page', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new DOMException('aborted due to timeout', 'TimeoutError'))
      .mockResolvedValueOnce(Response.json(benchmarkRollout))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchBenchmarkRolloutControl()

    expect(result.status).toBe('activated')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('blames read latency, not the token, when the status read keeps timing out', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockRejectedValue(new DOMException('aborted due to timeout', 'TimeoutError'))
    vi.stubGlobal('fetch', fetchMock)

    // The bug this replaces: an operator read "confirm platform exposes the
    // authenticated rollout-status endpoint and Backroom has its admin token"
    // off a timeout, and spent an hour on an endpoint and a token that were
    // both fine.
    const error = await fetchBenchmarkRolloutControl().catch((cause: unknown) => cause)

    expect(error).toBeInstanceOf(Error)
    const message = (error as Error).message
    expect(message).toContain('did not answer')
    expect(message).toContain('latency')
    expect(message).toContain('not the admin token')
    // Retries are bounded: two attempts, then an answer.
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('names the admin token only when the platform actually rejects it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValue(Response.json({ detail: 'invalid admin token' }, { status: 401 }))
    vi.stubGlobal('fetch', fetchMock)

    const error = await fetchBenchmarkRolloutControl().catch((cause: unknown) => cause)

    expect((error as Error).message).toContain('rejected')
    expect((error as Error).message).toContain('DITTO_ADMIN_API_TOKEN')
    // 401 is a verdict, not a blip: retrying it just repeats the rejection.
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('reports a platform fault as a platform fault', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    // A fresh Response per attempt: a body can only be read once, and the
    // retry genuinely re-fetches.
    const fetchMock = vi.fn(async () =>
      Response.json(
        { message: 'benchmark rollout status exceeded its 12s read budget' },
        { status: 503 },
      ),
    )
    vi.stubGlobal('fetch', fetchMock)

    const error = await fetchBenchmarkRolloutControl().catch((cause: unknown) => cause)

    const message = (error as Error).message
    expect(message).toContain('503')
    expect(message).toContain('read budget')
    expect(message).not.toContain('DITTO_ADMIN_API_TOKEN')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('carries a degraded section through so the console can say so', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          ...benchmarkRollout,
          active_contract_candidates: [],
          degraded_sections: ['active_contract_candidates'],
        }),
      ),
    )

    const result = await fetchBenchmarkRolloutControl()

    expect(result.degraded_sections).toEqual(['active_contract_candidates'])
  })

  it('treats a platform without the bounded read as nothing omitted', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(benchmarkRollout)))

    const result = await fetchBenchmarkRolloutControl()

    expect(result.degraded_sections).toEqual([])
  })

  it('starts a selected rollout with CAS, reason, confirmation, and attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const timeoutSpy = vi.spyOn(AbortSignal, 'timeout')
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ status: 'collecting' }))
      .mockResolvedValueOnce(
        Response.json({ ...benchmarkRollout, desired_version: 6, status: 'collecting' }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const result = await startBenchmarkRollout('operator@omniaura.ai', {
      desiredVersion: 6,
      expectedActiveVersion: 5,
      reason: 'v6 scorer capacity verified',
      confirmation: 'START BENCHMARK V6',
    })

    expect(result.status).toBe('collecting')
    expect(timeoutSpy).toHaveBeenNthCalledWith(1, 120_000)
    // The follow-up status read gets the status endpoint's own budget, which
    // outlasts the platform's server-side read budget on purpose.
    expect(timeoutSpy).toHaveBeenNthCalledWith(2, 25_000)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/benchmark-rollout/6',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer secret',
          'X-Admin-Actor': 'operator@omniaura.ai',
        }),
        body: JSON.stringify({
          actor: 'operator@omniaura.ai',
          reason: 'v6 scorer capacity verified',
          confirmation: 'START BENCHMARK V6',
          expected_active_version: 5,
        }),
      }),
    )
  })

  it('expands an open rollout with frozen-target guards and attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(
      Response.json({
        active_version: 7,
        desired_version: 8,
        status: 'collecting',
        blocked_reason: null,
        capability_bench_version: 8,
        canary_capable_validator_count: 4,
        v3_capable_validator_count: 4,
        current_hybrid_top_five: [],
        qualification_converged: false,
        members: [],
        expansion: { previous_target: 10, new_target: 15, appended_members: 5 },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await expandBenchmarkRollout('operator@omniaura.ai', {
      desiredVersion: 8,
      expectedActiveVersion: 7,
      expectedCurrentTarget: 10,
      newTarget: 15,
      reason: 'restore the intended top fifteen rollout cohort',
      confirmation: 'EXPAND BENCHMARK V8 TO 15',
    })

    expect(result.expansion).toEqual({
      previous_target: 10,
      new_target: 15,
      appended_members: 5,
    })
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/benchmark-rollout/8/expand',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer secret',
          'X-Admin-Actor': 'operator@omniaura.ai',
        }),
        body: JSON.stringify({
          actor: 'operator@omniaura.ai',
          reason: 'restore the intended top fifteen rollout cohort',
          confirmation: 'EXPAND BENCHMARK V8 TO 15',
          expected_active_version: 7,
          expected_current_target: 10,
          new_target: 15,
        }),
      }),
    )
  })

  it('supersedes only the selected open version with a distinct confirmation', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ status: 'superseded' }))
      .mockResolvedValueOnce(
        Response.json({ ...benchmarkRollout, desired_version: 6, status: 'superseded' }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const result = await supersedeBenchmarkRollout('operator@omniaura.ai', {
      desiredVersion: 6,
      reason: 'v6 contract must be replaced',
      confirmation: 'SUPERSEDE BENCHMARK V6',
    })

    expect(result.status).toBe('superseded')
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/benchmark-rollout/6/supersede',
      expect.objectContaining({ method: 'POST' }),
    )
  })

  it('selects active authority with CAS and explicit confirmation', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ active_version: 5 }))
      .mockResolvedValueOnce(Response.json({ ...benchmarkRollout, active_version: 5 }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await selectActiveBenchmark('operator@omniaura.ai', {
      desiredVersion: 5,
      expectedActiveVersion: 4,
      reason: 'restore completed v5 authority',
      confirmation: 'ACTIVATE BENCHMARK V5',
    })

    expect(result.active_version).toBe(5)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/benchmark-rollout/5/select-active',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          actor: 'operator@omniaura.ai',
          reason: 'restore completed v5 authority',
          confirmation: 'ACTIVATE BENCHMARK V5',
          expected_active_version: 4,
        }),
      }),
    )
  })

  it('rejects malformed rollout telemetry', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({ ...benchmarkRollout, canary_capable_validator_count: -1 }),
      ),
    )

    await expect(fetchBenchmarkRolloutControl()).rejects.toThrow()
  })
})

describe('artifact release administration', () => {
  const control = {
    current: {
      revision: 0,
      parent_revision: 0,
      disclosure: 'public',
      embargo_hours: 24,
      reason: 'Built-in privacy-first default',
      actor: 'platform',
      created_at: null,
    },
    history: [],
  }

  it('reads the effective embargo without mutating it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(control))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchArtifactReleaseControl()).resolves.toEqual(control)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/artifact-release-settings',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it.each([1, 2, 3])('preserves served gate evidence for diagnostic v%s without inventing it', async (schemaVersion) => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const release_gate = {
      version: 'completed-winner-emission-v1', automatic_confirmation_enabled: false,
      archive_provider: { configured: true, host: 'api.taostats.io', auth_mode: 'query', credential_configured: true },
      receipt_diagnostics: [{ report: {
        schema_version: schemaVersion, validator_hotkey: 'validator', netuid: 118, timestamp: 100,
        observation: { submission_status: 'accepted', submission_observed_at: 90,
          recovery_status: 'forwarding_platform_failed', recovery_observed_at: 100,
          page_receipts: 1, page_finalized: 1, page_forwarded: 0, page_deferred: 1,
          ...(schemaVersion >= 2 ? { last_validation: { error_count: 1, fields: ['provenance.champion_artifact_sha256:string_pattern_mismatch'] } } : {}),
          ...(schemaVersion === 3 ? { failure_context: { claimed_schema_version: 1, task_id: 12, claimed_epoch_index: 25017, claimed_commit_block: 9029300, attempt_id: '11111111-1111-4111-8111-111111111111' } } : {}),
        },
      }, received_at: '2026-09-18T00:00:00Z', stale: false }],
      receipt_diagnostics_has_more: false,
      pending_kings: 2,
      confirmed_kings: 1,
      rows_limit: 25,
      rows_has_more: false,
      rows: [{
        agent_id: '11111111-1111-4111-8111-111111111111',
        artifact_sha256: 'ab'.repeat(32),
        crowned_at: '2026-09-17T00:00:00Z',
        weight_confirmed_at: '2026-09-17T00:01:00Z',
        emission_confirmed_at: '2026-09-17T01:00:00Z',
        emission_block: 9000000,
        emission_block_hash: '0x' + '12'.repeat(32),
        emission_epoch_index: 25000,
        emission_ledger_digest: '34'.repeat(32),
      }],
    }
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json({ ...control, release_gate }))
      .mockResolvedValueOnce(Response.json(control)))
    expect((await fetchArtifactReleaseControl()).release_gate).toEqual(release_gate)
    expect((await fetchArtifactReleaseControl()).release_gate).toBeUndefined()
  })

  it('carries the collector stall signal and never invents one for an older Platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const gate = {
      version: 'completed-winner-emission-v2', automatic_confirmation_enabled: true,
      collector_cursor_block: 9200000,
      collector_blocked_reason: null,
      pending_kings: 3, confirmed_kings: 1, rows: [], rows_limit: 25, rows_has_more: false,
    }
    const stalled = {
      ...gate,
      collector_cursor_advanced_at: '2026-11-24T10:00:00Z',
      collector_stalled: true,
      collector_stall_after_seconds: 3600,
    }
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json({ ...control, release_gate: stalled }))
      .mockResolvedValueOnce(Response.json({ ...control, release_gate: gate })))
    // A stall with no blocked reason is still a stall.
    expect((await fetchArtifactReleaseControl()).release_gate).toMatchObject({
      collector_stalled: true,
      collector_blocked_reason: null,
      collector_cursor_advanced_at: '2026-11-24T10:00:00Z',
    })
    // Absent means unknown: it must not read as a current collector.
    const older = (await fetchArtifactReleaseControl()).release_gate
    expect(older).toBeDefined()
    expect(older?.collector_stalled).toBeUndefined()
  })

  it('writes CAS, reason, confirmation, and operator attribution before refreshing', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ ...control.current, embargo_hours: 12 }))
      .mockResolvedValueOnce(
        Response.json({
          current: { ...control.current, revision: 1, embargo_hours: 12 },
          history: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await updateArtifactReleaseSettings('operator@omniaura.ai', {
      expectedRevision: 0,
      disclosure: 'public',
      embargoHours: 12,
      reason: 'screening capacity is ready for staged release',
      confirmation: 'SET SOURCE EMBARGO 12 HOURS',
    })

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/artifact-release-settings',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@omniaura.ai' }),
        body: JSON.stringify({
          expected_revision: 0,
          disclosure: 'public',
          embargo_hours: 12,
          reason: 'screening capacity is ready for staged release',
          actor: 'operator@omniaura.ai',
          confirmation: 'SET SOURCE EMBARGO 12 HOURS',
        }),
      }),
    )
  })
})

describe('source release policy administration', () => {
  const control = {
    current: {
      revision: 1,
      parent_revision: 0,
      disclosure: 'public',
      embargo_hours: 48,
      reason: 'Adopt the agreed 48-hour window',
      actor: 'migration',
      created_at: '2026-07-24T12:00:00Z',
    },
    history: [],
  }

  it('sends the whole policy, including the field the platform would reset', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ ...control.current, revision: 2, disclosure: 'never' }),
      )
      .mockResolvedValueOnce(
        Response.json({
          current: { ...control.current, revision: 2, disclosure: 'never' },
          history: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await updateArtifactReleaseSettings('peyton@omniaura.ai', {
      expectedRevision: 1,
      disclosure: 'never',
      embargoHours: 48,
      reason: 'subnet policy: submitted source is not published',
      confirmation: 'SET SOURCE DISCLOSURE NEVER',
    })

    // The exact body matters more on this board than on most: an omitted
    // field is one the platform resets, and here that means the subnet's
    // release visibility changing as a side effect of an unrelated edit.
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/artifact-release-settings',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'peyton@omniaura.ai' }),
        body: JSON.stringify({
          expected_revision: 1,
          disclosure: 'never',
          embargo_hours: 48,
          reason: 'subnet policy: submitted source is not published',
          actor: 'peyton@omniaura.ai',
          confirmation: 'SET SOURCE DISCLOSURE NEVER',
        }),
      }),
    )
  })

  it('reads a withheld policy back without losing the retained window', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          current: { ...control.current, disclosure: 'never' },
          history: [control.current],
        }),
      ),
    )

    const read = await fetchArtifactReleaseControl()
    expect(read.current.disclosure).toBe('never')
    // Retained, not dropped: resuming release restores this window.
    expect(read.current.embargo_hours).toBe(48)
    expect(read.history[0].disclosure).toBe('public')
  })
})

describe('submission cooldown administration', () => {
  const control = {
    current: {
      revision: 1,
      parent_revision: 0,
      cooldown_seconds: 3600,
      fee_amount_rao: 40_000_000,
      reason: 'Initialize existing one-hour submission cooldown',
      actor: 'migration',
      created_at: '2026-07-24T12:00:00Z',
    },
    history: [],
  }

  it('reads and updates the platform-owned cooldown contract', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json({ ...control.current, cooldown_seconds: 1800 }))
      .mockResolvedValueOnce(
        Response.json({
          current: { ...control.current, revision: 2, parent_revision: 1, cooldown_seconds: 1800 },
          history: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    // An older Platform omits the per-competition fields; reads default them.
    await expect(fetchSubmissionSettingsControl()).resolves.toEqual({
      ...control,
      current: { ...control.current, competition_fees: {}, readmission_announced_at: null },
      effective_competition_fees: null,
      readmission: null,
    })
    await updateSubmissionSettings('operator@omniaura.ai', {
      expectedRevision: 1,
      cooldownSeconds: 1800,
      feeAmountRao: 40_000_000,
      reason: 'reduce cadence for the current capacity window',
      confirmation: 'SET SUBMISSION COOLDOWN 1800 SECONDS FEE 40000000 RAO',
    })

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/submission-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_revision: 1,
          cooldown_seconds: 1800,
          fee_amount_rao: 40_000_000,
          reason: 'reduce cadence for the current capacity window',
          actor: 'operator@omniaura.ai',
          confirmation: 'SET SUBMISSION COOLDOWN 1800 SECONDS FEE 40000000 RAO',
        }),
      }),
    )
  })
})

describe('stranded admission category (SN-485)', () => {
  it('accepts an omitted or null category and a known one', () => {
    const agentId = '11111111-1111-4111-8111-111111111111'
    const base = {
      agentId,
      expectedActiveVersion: 19,
      expectedSha256: 'a'.repeat(64),
      expectedPreviousScoreCount: 3,
      reason: 'owner asked to readmit after the era change',
      confirmation: strandedAdmissionConfirmation(agentId, 19),
    }
    expect(admitStrandedSubmissionInputSchema.parse(base).category).toBeUndefined()
    expect(admitStrandedSubmissionInputSchema.parse({ ...base, category: null }).category).toBeNull()
    expect(
      admitStrandedSubmissionInputSchema.parse({ ...base, category: 'ditto_fault' }).category,
    ).toBe('ditto_fault')
    expect(() =>
      admitStrandedSubmissionInputSchema.parse({ ...base, category: 'paid' }),
    ).toThrow()
  })
})

describe('list_readmissions (SN-485)', () => {
  it('pages both lanes and parses the readmission read', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const payload = {
      activation: {
        active: true,
        inactive_reasons: [],
        announced_at: '2026-12-01T00:00:00Z',
        effective_at: '2026-12-08T00:00:00Z',
        active_bench_version: 19,
        min_bench_version: 19,
        notice_period_seconds: 604800,
        fee_amount_rao: 75_000_000,
        fee_source: 'upload_default',
        settings_revision: 3,
      },
      cost_basis: {
        bench_version: 19,
        agents_sampled: 12,
        runs_per_evaluation: 3,
        median_run_cost_usd: 0.35,
        median_agent_cost_usd: 1.05,
        measured_at: '2026-12-09T00:00:00Z',
        source: 'Platform inference ledger',
      },
      bench_version: null,
      totals: { admitted: 1, admitted_amount_rao: 75_000_000 },
      free_admissions_by_category: { ditto_fault: 2, paid: 1 },
      paid: [
        {
          block_hash: '0x' + 'a'.repeat(64),
          extrinsic_index: 3,
          agent_id: '11111111-1111-4111-8111-111111111111',
          agent_name: 'stranded',
          miner_hotkey: '5Hot',
          miner_coldkey: '5Cold',
          bench_version: 19,
          rollout_id: null,
          outcome: 'admitted',
          funding: 'fresh',
          amount_rao: 75_000_000,
          refusal_reason: null,
          credit_audit: null,
          credit_spent: null,
          credit_expires_at: null,
          recorded_at: '2026-12-09T00:00:00Z',
          updated_at: '2026-12-09T00:00:00Z',
        },
      ],
      uploads: [],
      truncated: false,
      generated_at: '2026-12-09T00:00:00Z',
    }
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(payload))
    vi.stubGlobal('fetch', fetchMock)
    const read = await fetchReadmissions({ benchVersion: 19, offset: 100 })
    expect(read.paid[0].outcome).toBe('admitted')
    expect(read.totals.credited).toBe(0)
    expect(read.cost_basis?.median_agent_cost_usd).toBe(1.05)
    const url = String(fetchMock.mock.calls[0][0])
    expect(url).toContain('/api/v1/admin/readmissions?')
    expect(url).toContain('bench_version=19')
    expect(url).toContain('limit=100')
    expect(url).toContain('offset=100')
  })
})

describe('readmission activation (SN-485)', () => {
  it('reads the announcement and activation state without writing it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const readmission = {
      active: false,
      inactive_reasons: ['notice_period'],
      announced_at: '2026-12-01T00:00:00Z',
      effective_at: '2026-12-08T00:00:00Z',
      active_bench_version: 19,
      min_bench_version: 19,
      notice_period_seconds: 604800,
      fee_amount_rao: 75_000_000,
      fee_source: 'upload_default',
      settings_revision: 3,
    }
    const current = {
      revision: 3,
      parent_revision: 2,
      cooldown_seconds: 3600,
      fee_amount_rao: 75_000_000,
      competition_fees: {},
      readmission_announced_at: '2026-12-01T00:00:00Z',
      reason: 'record the readmission announcement',
      actor: 'operator@omniaura.ai',
      created_at: '2026-12-01T00:00:00Z',
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ current, history: [], effective_competition_fees: [], readmission }),
      )
      .mockResolvedValueOnce(Response.json(current))
      .mockResolvedValueOnce(
        Response.json({ current, history: [], effective_competition_fees: [], readmission }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const control = await fetchSubmissionSettingsControl()
    expect(control.readmission).toEqual(readmission)
    expect(control.current.readmission_announced_at).toBe('2026-12-01T00:00:00Z')

    // A cooldown write never names the announcement, so Platform carries it
    // forward: Backroom cannot set or clear it.
    await updateSubmissionSettings('operator@omniaura.ai', {
      expectedRevision: 3,
      cooldownSeconds: 3600,
      feeAmountRao: 75_000_000,
      reason: 'keep the cooldown as it is',
      confirmation: 'SET SUBMISSION COOLDOWN 3600 SECONDS FEE 75000000 RAO',
    })
    const body = JSON.parse(String(fetchMock.mock.calls[1][1].body))
    expect(body).not.toHaveProperty('readmission_announced_at')
  })
})

describe('per-competition submission fees and terms', () => {
  const generatorFee = { fee_amount_rao: 500_000_000, fee_required: null }
  const priced = {
    current: {
      revision: 2,
      parent_revision: 1,
      cooldown_seconds: 3600,
      fee_amount_rao: 200_000_000,
      competition_fees: { generator: generatorFee },
      readmission_announced_at: null,
      reason: 'price the generator competition',
      actor: 'operator@omniaura.ai',
      created_at: '2026-10-26T12:00:00Z',
    },
    history: [],
    readmission: null,
    effective_competition_fees: [
      {
        competition: 'memory',
        fee_amount_rao: 200_000_000,
        amount_source: 'default',
        fee_required: true,
        required_source: 'always',
      },
      {
        competition: 'generator',
        fee_amount_rao: 500_000_000,
        amount_source: 'override',
        fee_required: true,
        required_source: 'competition_settings',
      },
    ],
  }

  it('builds the exact phrase for an override map', () => {
    expect(
      submissionSettingsConfirmation(3600, 200_000_000, {
        router: { fee_amount_rao: null, fee_required: null },
        generator: { fee_amount_rao: 500_000_000, fee_required: null },
      }),
    ).toBe(
      'SET SUBMISSION COOLDOWN 3600 SECONDS FEE 200000000 RAO; GENERATOR FEE 500000000 RAO REQUIRED INHERIT',
    )
    expect(
      submissionSettingsConfirmation(60, 1, { generator: { fee_amount_rao: null, fee_required: false } }),
    ).toBe('SET SUBMISSION COOLDOWN 60 SECONDS FEE 1 RAO; GENERATOR FEE INHERIT REQUIRED NO')
    expect(submissionSettingsConfirmation(60, 1, {})).toBe(
      'SET SUBMISSION COOLDOWN 60 SECONDS FEE 1 RAO; ALL COMPETITIONS INHERIT',
    )
    expect(submissionSettingsConfirmation(60, 1)).toBe('SET SUBMISSION COOLDOWN 60 SECONDS FEE 1 RAO')
    expect(() =>
      updateSubmissionSettingsInputSchema.parse({
        expectedRevision: 1,
        cooldownSeconds: 60,
        feeAmountRao: 1,
        competitionFees: { memory: { fee_amount_rao: 5 } },
        reason: 'price the memory lane',
        confirmation: 'x',
      }),
    ).toThrow()
  })

  it('sends a generator price and verifies the stored revision carries it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(priced.current))
      .mockResolvedValueOnce(Response.json(priced))
    vi.stubGlobal('fetch', fetchMock)
    const confirmation =
      'SET SUBMISSION COOLDOWN 3600 SECONDS FEE 200000000 RAO; GENERATOR FEE 500000000 RAO REQUIRED INHERIT'

    await expect(
      updateSubmissionSettings('operator@omniaura.ai', {
        expectedRevision: 1,
        cooldownSeconds: 3600,
        feeAmountRao: 200_000_000,
        competitionFees: { generator: { fee_amount_rao: 500_000_000 } },
        reason: 'price the generator competition',
        confirmation,
      }),
    ).resolves.toEqual(priced)
    expect(JSON.parse(String(fetchMock.mock.calls[0][1].body))).toEqual({
      expected_revision: 1,
      cooldown_seconds: 3600,
      fee_amount_rao: 200_000_000,
      competition_fees: { generator: generatorFee },
      reason: 'price the generator competition',
      actor: 'operator@omniaura.ai',
      confirmation,
    })
  })

  it('refuses to report a price Platform did not store', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const unpriced = {
      ...priced,
      current: { ...priced.current, competition_fees: {} },
    }
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(Response.json(unpriced.current))
        .mockResolvedValueOnce(Response.json(unpriced)),
    )
    await expect(
      updateSubmissionSettings('operator@omniaura.ai', {
        expectedRevision: 1,
        cooldownSeconds: 3600,
        feeAmountRao: 200_000_000,
        competitionFees: { generator: { fee_amount_rao: 500_000_000 } },
        reason: 'price the generator competition',
        confirmation: 'anything',
      }),
    ).rejects.toThrow(/predates per-competition fees/)
  })

  it('reads every competition\'s terms and tolerates an older Platform', async () => {
    const terms = {
      competitions: [
        {
          competition: 'generator',
          accepting: true,
          deliverable: {
            kind: 'generator_source_archive',
            format: 'gzip-compressed tar of a Go main module',
            contract_version: 'dittobench-generator/v1',
            required_files: ['go.mod'],
            limits: [
              {
                name: 'max_archive_bytes',
                value: 4194304,
                unit: 'bytes',
                source: 'code',
                reference: 'ditto.generator_archive.MAX_ARCHIVE_BYTES',
                description: 'the compressed source archive',
              },
            ],
            upload_endpoint: '/api/v1/generator/submissions',
            signature_payload: 'ditto-generator-v1:{hotkey}',
            notes: [],
          },
          cooldown: {
            seconds: 3600,
            scope: 'hotkey',
            source: 'setting',
            reference: 'generator_competition.upload_cooldown_seconds',
          },
          fee: {
            required: true,
            amount_rao: 500_000_000,
            amount_source: 'override',
            required_source: 'competition_settings',
            send_address: '5Fee',
            asset: 'TAO',
            settings_revision: 2,
          },
          terms_endpoint: '/api/v1/generator/upload-terms',
          readmission: null,
        },
      ],
    }
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(terms))
    vi.stubGlobal('fetch', fetchMock)
    await expect(fetchCompetitionSubmissionTerms()).resolves.toEqual({ ...terms, note: null })
    expect(String(fetchMock.mock.calls[0][0])).toContain('/api/v1/public/submission-terms')

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(Response.json({ detail: 'Not Found' }, { status: 404 })),
    )
    const older = await fetchCompetitionSubmissionTerms()
    expect(older.competitions).toBeNull()
    expect(older.note).toMatch(/predates per-competition submission terms/)
  })
})

describe('hotkey-level ban administration', () => {
  const hotkey = '5FKbkmKbJHTgsELVPigLJqbmovaviDN7dHZzX7UJ6xoqG4fx'
  const bannedAt = '2026-08-18T03:57:07.967881Z'
  const activeBan = {
    hotkey,
    reason: 'benchmark emulation on agent 11ad9203-0860-40a9-9432-059b4ef68865',
    banned_at: bannedAt,
  }
  const action = {
    seq: 1,
    hotkey,
    action: 'unban' as const,
    actor: 'operator@omniaura.ai',
    reason: 'allow rebuilt architecture to submit under current screening',
    previous_reason: activeBan.reason,
    previous_banned_at: bannedAt,
    recorded_at: '2026-08-28T17:00:00Z',
  }

  it('lists and reads exact active bans', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ total: 1, bans: [activeBan] }))
      .mockResolvedValueOnce(
        Response.json({ hotkey, banned: true, active_ban: activeBan, history: [] }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchHotkeyBans(25, 50)).resolves.toEqual({ total: 1, bans: [activeBan] })
    await expect(fetchHotkeyBan({ hotkey, historyLimit: 7 })).resolves.toMatchObject({
      hotkey,
      banned: true,
      active_ban: activeBan,
    })
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/hotkey-bans?limit=25&offset=50',
      expect.any(Object),
    )
  })

  it('unbans with the exact guard and re-reads the audited state', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const cleared = { hotkey, banned: false, active_ban: null, history: [action] }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ hotkey, banned: false, action }))
      .mockResolvedValueOnce(Response.json(cleared))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      unbanHotkey(
        {
          hotkey,
          expectedBannedAt: bannedAt,
          reason: action.reason,
          confirmation: `UNBAN HOTKEY ${hotkey}`,
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(cleared)
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      `https://platform-api.heyditto.ai/api/v1/admin/hotkey-bans/${hotkey}/unban`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@omniaura.ai' }),
      }),
    )
  })

  it('rejects an inexact confirmation before calling Platform', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(
      unbanHotkey(
        {
          hotkey,
          expectedBannedAt: bannedAt,
          reason: action.reason,
          confirmation: 'UNBAN HOTKEY another-key',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(`confirmation must be exactly UNBAN HOTKEY ${hotkey}`)
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('submission deposit address administration', () => {
  const oldAddress = '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY'
  const newAddress = '5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty'
  const control = {
    current: {
      revision: 0,
      parent_revision: 0,
      payment_address: oldAddress,
      reason: 'Boot-configured submission deposit address',
      actor: 'platform',
      created_at: null,
    },
    history: [],
  }

  it('reads and updates the UI-only platform control', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(
        Response.json({
          current: { ...control.current, revision: 1, payment_address: newAddress },
          history: [],
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          current: { ...control.current, revision: 1, payment_address: newAddress },
          history: [],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchSubmissionDepositAddressControl()).resolves.toEqual(control)
    await updateSubmissionDepositAddress('operator@omniaura.ai', {
      expectedRevision: 0,
      paymentAddress: newAddress,
      reason: 'move submission earnings to the treasury coldkey',
      confirmation: `SET SUBMISSION DEPOSIT ADDRESS ${newAddress}`,
    })

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/submission-deposit-address',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_revision: 0,
          payment_address: newAddress,
          reason: 'move submission earnings to the treasury coldkey',
          actor: 'operator@omniaura.ai',
          confirmation: `SET SUBMISSION DEPOSIT ADDRESS ${newAddress}`,
        }),
      }),
    )
  })
})

describe('clean-board policy administration', () => {
  const settings = (enabled: boolean, share = 0.5) => ({
    enabled,
    unattested_slot_burn_share: share,
    attestation_grace_seconds: 86_400,
  })
  const control = (enabled: boolean, revision = 0) => ({
    current: revision === 0 ? [] : [
      {
        revision,
        parent_revision: revision - 1,
        scope: '*',
        settings: settings(enabled),
        reason: 'owner-approved clean board rollout',
        actor: 'operator@omniaura.ai',
        created_at: '2026-11-27T12:00:00Z',
        checksum: 'ab'.repeat(32),
      },
    ],
    history: [],
    default: settings(false),
    effective: {
      revision,
      scope: '*',
      settings: settings(enabled),
      checksum: revision === 0 ? '' : 'ab'.repeat(32),
      source: revision === 0 ? 'default' : 'revision',
      max_age_seconds: 5,
      required_protocol: 36,
      served: false,
    },
  })

  it('reads the policy and appends a revision, returning the refreshed read', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const before = control(false)
    const after = control(true, 1)
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(before))
      .mockResolvedValueOnce(Response.json(after.current[0]))
      .mockResolvedValueOnce(Response.json(after))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchCleanBoardSettings()).resolves.toEqual(before)
    await expect(
      setCleanBoardSettings(
        {
          expectedRevision: 0,
          settings: settings(true),
          reason: 'owner-approved clean board rollout',
          confirmation: 'APPLY CLEAN BOARD POLICY',
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(after)
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/clean-board-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: settings(true),
          reason: 'owner-approved clean board rollout',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY CLEAN BOARD POLICY',
        }),
      }),
    )
  })

  it('refuses an out-of-range share or a wrong phrase before the platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    for (const input of [
      { settings: settings(true, 1.5), confirmation: 'APPLY CLEAN BOARD POLICY' },
      { settings: settings(true), confirmation: 'APPLY' },
    ]) {
      await expect(
        setCleanBoardSettings(
          { expectedRevision: 0, reason: 'owner-approved clean board rollout', ...input },
          'operator@omniaura.ai',
        ),
      ).rejects.toThrow()
    }
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('names the recovery when the platform refuses a stale revision', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(
        Response.json(
          {
            message:
              'clean board settings changed; refresh before applying (expected 0, current 2)',
          },
          { status: 409 },
        ),
      ),
    )
    await expect(
      setCleanBoardSettings(
        {
          expectedRevision: 0,
          settings: settings(true),
          reason: 'owner-approved clean board rollout',
          confirmation: 'APPLY CLEAN BOARD POLICY',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/re-read get_clean_board_policy/)
  })
})

describe('emission burn administration', () => {
  const control = (burn_share: number, revision = 0) => ({
    current: revision === 0 ? [] : [
      {
        revision,
        parent_revision: revision - 1,
        scope: '*',
        settings: { burn_share },
        reason: 'owner-approved emission burn change',
        actor: 'operator@omniaura.ai',
        created_at: '2026-08-08T12:00:00Z',
        checksum: 'ab'.repeat(32),
      },
    ],
    history: [],
    default: { burn_share: 0 },
    effective: {
      revision,
      scope: '*',
      settings: { burn_share },
      checksum: revision === 0 ? '' : 'ab'.repeat(32),
      source: revision === 0 ? 'default' : 'revision',
      max_age_seconds: 5,
      miner_emission_share: 1 - burn_share,
      min_burn_share: 0,
      max_burn_share: 1,
      live_validator_count: 3,
      rank_shares_served: false,
    },
  })

  it('reads the policy and appends a revision, returning the refreshed read', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const before = control(0)
    const after = control(0.4, 1)
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(before))
      .mockResolvedValueOnce(Response.json(after.current[0]))
      .mockResolvedValueOnce(Response.json(after))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchBurnSettings()).resolves.toEqual(before)
    await expect(
      setBurnSettings(
        {
          expectedRevision: 0,
          settings: { burn_share: 0.4 },
          reason: 'owner-approved emission burn change',
          confirmation: 'APPLY BURN SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(after)

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/burn-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: { burn_share: 0.4 },
          reason: 'owner-approved emission burn change',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY BURN SETTINGS',
        }),
      }),
    )
  })

  it('rejects a share outside the unit interval before it reaches the platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setBurnSettings(
        {
          expectedRevision: 0,
          settings: { burn_share: 1.5 },
          reason: 'owner-approved emission burn change',
          confirmation: 'APPLY BURN SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('names the recovery when the platform refuses a stale revision', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(
        Response.json(
          {
            message:
              'burn settings changed; refresh before applying (expected 0, current 2)',
          },
          { status: 409 },
        ),
      ),
    )

    await expect(
      setBurnSettings(
        {
          expectedRevision: 0,
          settings: { burn_share: 0.4 },
          reason: 'owner-approved emission burn change',
          confirmation: 'APPLY BURN SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/Nothing was applied: re-read get_burn_settings/)
  })
})

describe('continual retest administration', () => {
  // The policy fields the platform grew after this page shipped. Two different
  // fill-ins, and they differ on exactly one field: reading an absent field
  // yields the platform's own default, while a build old enough to omit
  // wave_membership predates #489 and is folding `strict`.
  const readDefaults = {
    tie_weighting_mode: 'disabled' as const,
    statistical_band_mode: 'disabled' as const,
    ledger_pin_mode: 'epoch' as const,
    crown_incumbent_mode: 'disabled' as const,
    crown_gate_mode: 'disabled' as const,
    crown_duel_mode: 'disabled' as const,
    min_dethrone_confirmations: 3,
    champion_standing_rank: 3,
    wave_membership: 'participants',
    retest_cohort_size: 5,
    retest_eligibility_mode: 'fixed',
    retest_eligibility_z: 1.64,
    retest_cohort_max_size: 25,
    wave_cadence_tempos: 0,
    wave_seeds_per_window: 3,
    retest_mode: 'continual' as const,
    season_duel_seeds: 3,
    season_duel_rotation_seeds: false,
  }
  const legacyEquivalent = {
    ...readDefaults,
    wave_membership: 'strict',
    ledger_pin_mode: 'live' as const,
  }
  const settings = {
    aggregate_mode: 'fleet_ready',
    idle_retests_enabled: false,
    rollout_standdown: 'capable_validators',
    ...readDefaults,
  }
  const control = {
    current: [],
    history: [],
    default: settings,
    effective: {
      revision: 0,
      scope: '*',
      settings,
      checksum: '',
      source: 'default',
      fleet_protocol_ready: false,
      aggregate_active: false,
      tie_weighting_fleet_ready: false,
      tie_weighting_active: false,
      statistical_band_fleet_ready: false,
      statistical_band_active: false,
      statistical_band_required_protocol: 29,
      crown_incumbent_fleet_ready: false,
      crown_incumbent_active: false,
      crown_incumbent_required_protocol: 27,
      crown_gate_fleet_ready: false,
      crown_gate_active: false,
      crown_gate_required_protocol: 34,
      crown_duel_fleet_ready: false,
      crown_duel_active: false,
      crown_duel_required_protocol: 35,
      ledger_pin: null,
      max_age_seconds: 5,
      open_rollout_desired_version: null,
      rollout_standdown_active: false,
      emission_set_size: 5,
      max_retest_cohort_size: 25,
      max_retest_eligibility_z: 3,
      eligible_agent_count: null,
      resolved_cohort_size: null,
    },
  }
  const supportFor = (carried: boolean) => ({
    tie_weighting_mode: carried,
    statistical_band_mode: carried,
    ledger_pin_mode: carried,
    crown_incumbent_mode: carried,
    crown_gate_mode: carried,
    crown_duel_mode: carried,
    min_dethrone_confirmations: carried,
    champion_standing_rank: carried,
    retest_cohort_size: carried,
    wave_membership: carried,
    retest_eligibility_mode: carried,
    retest_eligibility_z: carried,
    retest_cohort_max_size: carried,
    wave_cadence_tempos: carried,
    wave_seeds_per_window: carried,
    retest_mode: carried,
    season_duel_seeds: carried,
    season_duel_rotation_seeds: carried,
  })
  // The platform carries every field, so reads and writes both keep them.
  const supported = {
    ...control,
    field_support: supportFor(true),
    cohort_sizing_supported: true,
  }

  it('reads and appends the exact platform-owned policy contract', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const nextSettings = {
      aggregate_mode: 'enabled',
      tie_weighting_mode: 'disabled' as const,
      statistical_band_mode: 'disabled' as const,
      ledger_pin_mode: 'epoch' as const,
      crown_incumbent_mode: 'disabled' as const,
      crown_gate_mode: 'disabled' as const,
      crown_duel_mode: 'disabled' as const,
      min_dethrone_confirmations: 3,
      champion_standing_rank: 3,
      idle_retests_enabled: true,
      rollout_standdown: 'all',
      wave_membership: 'participants',
      retest_cohort_size: 10,
      retest_eligibility_mode: 'fixed',
      retest_eligibility_z: 1.64,
      retest_cohort_max_size: 25,
      wave_cadence_tempos: 0,
      wave_seeds_per_window: 3,
      retest_mode: 'continual' as const,
      season_duel_seeds: 3,
      season_duel_rotation_seeds: false,
    }
    const enabled = {
      ...control,
      effective: {
        ...control.effective,
        revision: 1,
        settings: nextSettings,
        aggregate_active: true,
      },
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(Response.json(enabled))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchContinualRetestSettings()).resolves.toEqual(supported)
    await expect(
      setContinualRetestSettings(
        {
          expectedRevision: 0,
          settings: nextSettings,
          reason: 'activate completed waves and use spare capacity',
          confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual({
      ...enabled,
      field_support: supportFor(true),
      cohort_sizing_supported: true,
    })

    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      'https://platform-api.heyditto.ai/api/v1/admin/continual-retest-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: nextSettings,
          reason: 'activate completed waves and use spare capacity',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
        }),
      }),
    )
  })

  it('refuses a write that omits the cohort size', async () => {
    // A revision stores the whole policy. Letting this through would write the
    // default 5 over a widened cohort as a side effect of flipping a switch.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setContinualRetestSettings(
        {
          expectedRevision: 0,
          settings: {
            aggregate_mode: 'enabled',
            idle_retests_enabled: true,
            rollout_standdown: 'all',
          },
          reason: 'flip the aggregate switch and nothing else',
          confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  const legacySettings = { aggregate_mode: 'fleet_ready', idle_retests_enabled: false }
  const legacyPayload = {
    current: [],
    history: [],
    default: legacySettings,
    effective: {
      revision: 0,
      scope: '*',
      settings: legacySettings,
      checksum: '',
      source: 'default',
      fleet_protocol_ready: false,
      aggregate_active: false,
      max_age_seconds: 5,
    },
  }

  it('defaults the stand-down policy when the platform predates it', async () => {
    // Backroom can deploy ahead of the platform. Reading must degrade to the
    // safe default rather than throwing and blanking the operator page.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json(legacyPayload)))

    await expect(fetchContinualRetestSettings()).resolves.toEqual({
      ...control,
      field_support: supportFor(false),
      cohort_sizing_supported: false,
    })
  })

  it('writes the rest of the policy to a platform that has no cohort size', async () => {
    // The platform request model forbids unknown fields, so sending one it does
    // not carry 422s the whole revision — the aggregate mode and the idle
    // switch included. Those it understands, and they must still land.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(legacyPayload))
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(Response.json(legacyPayload))
    vi.stubGlobal('fetch', fetchMock)

    await setContinualRetestSettings(
      {
        expectedRevision: 0,
        settings: {
          aggregate_mode: 'enabled',
          idle_retests_enabled: true,
          rollout_standdown: 'all',
          ...legacyEquivalent,
        },
        reason: 'fold completed waves on the current platform build',
        confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
      },
      'operator@omniaura.ai',
    )

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/continual-retest-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: {
            aggregate_mode: 'enabled',
            idle_retests_enabled: true,
            rollout_standdown: 'all',
          },
          reason: 'fold completed waves on the current platform build',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
        }),
      }),
    )
  })

  it('refuses to widen the cohort on a platform that cannot honour it', async () => {
    // Dropping the field here instead would answer "top 25" with five and call
    // it success, which is the silent collapse the write schema exists to stop.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(legacyPayload))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setContinualRetestSettings(
        {
          expectedRevision: 0,
          settings: {
            aggregate_mode: 'fleet_ready',
            idle_retests_enabled: false,
            rollout_standdown: 'capable_validators',
            ...legacyEquivalent,
            retest_cohort_size: 25,
          },
          reason: 'deeper list of good agents. top 25',
          confirmation: 'APPLY CONTINUAL RETEST SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/does not accept a retest cohort size/)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})

describe('queue policy administration', () => {
  const settings = {
    rescore_cohort_size: 10,
    priority_cohort_size: 5,
    lane_cycle_size: 4,
    fresh_submission_slots: [0, 1, 3],
    owner_concurrent_submission_limit: 2,
    similarity_budget: {
      enabled: true,
      concurrent_submission_limit: 1,
      jaccard_threshold: 0.9,
      containment_threshold: 0.95,
    },
    prev_gen_carryover: {
      enabled: false,
      max_agents: 10,
      min_score_count: 2,
      include_exhausted: false,
      dedupe_scope: 'coldkey',
      require_cohort_complete: true,
      require_desired_era_drained: true,
    },
    lineage_reference_mode: 'same_owner_version',
  }
  const control = {
    current: [],
    history: [],
    default: settings,
    effective: {
      revision: 0,
      scope: '*',
      settings,
      checksum: '',
      source: 'default',
      open_rollout_desired_version: null,
      open_rollout_rescore_cohort_target: null,
      open_rollout_priority_cohort_target: null,
      open_rollout_overrides_setting: false,
      rollout_locked_fields: [],
      rollout_is_open: false,
      min_cohort_size: 5,
      max_cohort_size: 25,
    },
  }

  it('reads and appends the exact platform-owned policy contract', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const nextSettings = {
      ...settings,
      rescore_cohort_size: 20,
      priority_cohort_size: 8,
      prev_gen_carryover: { ...settings.prev_gen_carryover, enabled: true, min_score_count: 0 },
    }
    const applied = {
      ...control,
      effective: { ...control.effective, revision: 1, settings: nextSettings, source: 'revision' },
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(Response.json(applied))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchQueuePolicySettings()).resolves.toEqual(control)
    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 0,
          settings: nextSettings,
          reason: 'widen the rescore cohort and admit stranded prior-generation work',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(applied)

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/queue-policy-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: nextSettings,
          reason: 'widen the rescore cohort and admit stranded prior-generation work',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        }),
      }),
    )
  })

  it('surfaces the platform refusal of a live lane change during an open rollout', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const detail =
      'lane_cycle_size cannot change while benchmark rollout 8 is open: the lane counter is completed jobs since rollout start mod N'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ detail }, { status: 409 }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 3,
          settings: { ...settings, lane_cycle_size: 6, fresh_submission_slots: [0, 1, 2, 4] },
          reason: 'lengthen the lane cycle for the onboarding wave',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(detail)
    // Nothing is re-read after a refusal, so the operator cannot mistake a
    // fresh GET for a successful apply.
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('names the recovery for a stale expected revision', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(
        Response.json(
          { detail: 'queue policy settings changed; refresh before applying (expected 0, current 2)' },
          { status: 409 },
        ),
      ),
    )

    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 0,
          settings,
          reason: 'restore the shipped lane cycle after the wave',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/expected 0, current 2.*get_queue_policy_settings/s)
  })

  const validationRefusal = {
    error_code: 3001,
    message: 'request validation failed',
    request_id: 'req-validation',
  }
  const legacyBlock = {
    mode: 'off',
    integrity_double_check_mode: 'off',
    min_cohort_size: 8,
    composite_mad_multiplier: 6,
    axis_mad_multiplier: 6,
    min_composite_delta: 0.1,
    min_axis_delta: 0.15,
  }

  it('carries the live deferred_source_review block to a platform that still requires it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    // A platform released before the retirement: it still returns the block
    // and 422s a write without it. Release deploys Platform and Backroom in
    // parallel, so this Backroom can meet that platform.
    const legacyControl = {
      ...control,
      effective: {
        ...control.effective,
        revision: 16,
        source: 'revision',
        settings: { ...settings, deferred_source_review: legacyBlock },
      },
    }
    const nextSettings = { ...settings, rescore_cohort_size: 8 }
    const fetchMock = vi
      .fn()
      // The exact envelope that platform sends: field names stay in its logs.
      .mockResolvedValueOnce(Response.json(validationRefusal, { status: 422 }))
      .mockResolvedValueOnce(Response.json(legacyControl))
      .mockResolvedValueOnce(Response.json({ revision: 17 }))
      .mockResolvedValueOnce(Response.json(legacyControl))
    vi.stubGlobal('fetch', fetchMock)

    await setQueuePolicySettings(
      {
        expectedRevision: 16,
        settings: nextSettings,
        reason: 'shrink the rescore cohort to eight',
        confirmation: 'APPLY QUEUE POLICY SETTINGS',
      },
      'operator@omniaura.ai',
    )

    expect(fetchMock).toHaveBeenCalledTimes(4)
    const bodyOf = (call: number) =>
      JSON.parse(String((fetchMock.mock.calls[call] as [string, RequestInit])[1].body))
    expect(bodyOf(0).settings).toEqual(nextSettings)
    expect(bodyOf(2)).toEqual({
      scope: '*',
      expected_revision: 16,
      settings: { ...nextSettings, deferred_source_review: legacyBlock },
      reason: 'shrink the rescore cohort to eight',
      actor: 'operator@omniaura.ai',
      confirmation: 'APPLY QUEUE POLICY SETTINGS',
    })
  })

  it('keeps a validation 422 from a retired platform as the refusal and never resends', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(validationRefusal, { status: 422 }))
      // The retired platform no longer returns the block.
      .mockResolvedValueOnce(Response.json(control))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 0,
          settings,
          reason: 'restore the shipped lane cycle after the wave',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/request validation failed.*get_queue_policy_settings/s)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect((fetchMock.mock.calls[1] as [string, RequestInit])[1].method).toBe('GET')
  })

  it('never retries an unrelated 422, even from a platform that still requires the block', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    // A route refusal carries its own detail and the HTTP-exception code, not
    // the validation code, so it is a decision on this write, not a missing
    // field the carryover could satisfy.
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json(
          {
            error_code: 3002,
            message: "queue policy is subnet-global; scope must be '*'",
            request_id: 'req-scope',
          },
          { status: 422 },
        ),
      )
      .mockResolvedValue(
        Response.json({
          ...control,
          effective: {
            ...control.effective,
            settings: { ...settings, deferred_source_review: legacyBlock },
          },
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 0,
          settings,
          reason: 'restore the shipped lane cycle after the wave',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/scope must be '\*'.*get_queue_policy_settings/s)
    // No carryover read and no second POST.
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('rejects an unsatisfiable lane policy before any admin call', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setQueuePolicySettings(
        {
          expectedRevision: 0,
          settings: { ...settings, fresh_submission_slots: [] },
          reason: 'stop serving fresh submissions for the rollout window',
          confirmation: 'APPLY QUEUE POLICY SETTINGS',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('screener policy activation', () => {
  const revision = (n: number) => ({
    revision: n,
    parent_revision: n - 1,
    target_policy_version: 11,
    activate_at: '2026-08-29T13:00:00Z',
    rescreen_scored: true,
    reason: 'scheduled v11 activation for the planner-forced I7 amendment',
    actor: 'peyton@omniaura.ai',
    created_at: '2026-08-28T12:00:00Z',
    state: 'pending',
  })
  const view = {
    effective_policy_version: 10,
    floor_policy_version: 10,
    builtin_policy_version: 11,
    latest: revision(3),
    revisions: [revision(3), revision(2)],
    fleet: null,
  }

  it('parses the activation view the platform answers with', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(view))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchScreenerPolicyActivation()).resolves.toEqual(view)
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/screener-policy-activation',
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('parses an untouched surface that has never scheduled an activation', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(
        Response.json({
          effective_policy_version: 10,
          floor_policy_version: 10,
          builtin_policy_version: 11,
          latest: null,
          revisions: [],
          fleet: null,
        }),
      ),
    )

    await expect(fetchScreenerPolicyActivation()).resolves.toMatchObject({
      latest: null,
      revisions: [],
      fleet: null,
    })
  })
})

describe('copy review admin service', () => {
  const activeListMetadata = {
    generation: 'active' as const,
    active_bench_version: 8,
  }

  it('joins bounded durable rows to the separately fetched current comparison', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    process.env.DITTO_PLATFORM_API_BASE_URL = 'https://platform.example.test'
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ items: [review], count: 1, limit: 200, offset: 0, ...activeListMetadata }))
      .mockResolvedValueOnce(Response.json(comparison))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCopyReviews()

    expect(fetchMock.mock.calls[0]?.[0]).toContain('status=pending&generation=active&limit=200&offset=0')
    expect(fetchMock.mock.calls[1]?.[0]).toContain(`${review.agent_id}/current-comparison`)
    expect(result.bulk_eligible_count).toBe(1)
    expect(result.items[0]?.current_comparison).toMatchObject({
      availability: 'available',
      bulk_eligible: true,
      current_decision: 'clear',
    })
  })

  it('fails a comparison closed without losing the review row', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ items: [review], count: 1, limit: 200, offset: 0, ...activeListMetadata }))
      .mockResolvedValueOnce(Response.json({ detail: 'current comparison unavailable' }, { status: 409 }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCopyReviews()

    expect(result.bulk_eligible_count).toBe(0)
    expect(result.items[0]?.current_comparison).toEqual({
      availability: 'unavailable',
      bulk_eligible: false,
      reason: 'current comparison unavailable',
    })
  })

  it('consumes embedded comparisons in one request when the platform provides them', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const embedded = { ...review, current_comparison: comparison }
    const unavailableRow = {
      ...review,
      review_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
      agent_id: '33333333-3333-4333-8333-333333333333',
      current_comparison: {
        availability: 'unavailable',
        bulk_eligible: false,
        reason: 'current comparison unavailable',
      },
    }
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ items: [embedded, unavailableRow], count: 2, limit: 200, offset: 0, ...activeListMetadata }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCopyReviews()

    // One list request, zero per-row comparison fan-out.
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0]?.[0]).toContain('include=current_comparison')
    expect(result.bulk_eligible_count).toBe(1)
    expect(result.items[1]?.current_comparison.availability).toBe('unavailable')
  })

  it('serves repeat views from the TTL cache and invalidates on resolve', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const resolved = {
      ...review,
      status: 'resolved',
      resolved_at: '2026-07-16T12:00:00Z',
      resolved_by: 'operator@example.com',
      resolution: 'clear',
      resolution_reason: 'cleared',
    }
    const fetchMock = vi.fn((url: string | URL, init?: RequestInit) => {
      const target = String(url)
      if (init?.method === 'POST') {
        return Promise.resolve(
          Response.json({ review: resolved, agent_status: 'scored', idempotent: false }),
        )
      }
      if (target.includes('current-comparison')) {
        return Promise.resolve(Response.json(comparison))
      }
      return Promise.resolve(
        Response.json({ items: [review], count: 1, limit: 200, offset: 0, ...activeListMetadata }),
      )
    })
    vi.stubGlobal('fetch', fetchMock)

    await fetchCopyReviews()
    await fetchCopyReviews()
    // One list fetch + one comparison: the second view is a cache hit.
    expect(fetchMock).toHaveBeenCalledTimes(2)

    await resolveCopyReview(
      { agentId: review.agent_id, resolution: 'clear', reason: 'cleared' },
      'operator@example.com',
    )
    await fetchCopyReviews()
    // Resolve (1 call) invalidated the cache, so the next view rebuilds (2 calls).
    expect(fetchMock).toHaveBeenCalledTimes(5)
  })

  it('carries the matched submission identity when the platform provides it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const named = {
      ...review,
      original: {
        ...review.original,
        duplicate_of_name: 'jackie',
        duplicate_of_version: 3,
        duplicate_of_hotkey: '5G9QoBvJLt',
        duplicate_of_submitted_at: '2026-07-15T04:52:56Z',
      },
    }
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ items: [named], count: 1, limit: 200, offset: 0, ...activeListMetadata }))
      .mockResolvedValueOnce(Response.json(comparison))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCopyReviews()

    expect(result.items[0]?.original.duplicate_of_name).toBe('jackie')
    expect(result.items[0]?.original.duplicate_of_version).toBe(3)
  })

  it('sends canonical clear and parses the durable idempotent response', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const resolved = {
      ...review,
      status: 'resolved',
      resolved_at: '2026-07-16T12:00:00Z',
      resolved_by: 'operator@example.com',
      resolution: 'clear',
      resolution_reason: 'Current calibrated evidence is clear',
    }
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ review: resolved, agent_status: 'scored', idempotent: false }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await resolveCopyReview(
      { agentId: review.agent_id, resolution: 'clear', reason: 'Current calibrated evidence is clear' },
      'operator@example.com',
    )

    expect(result.review.resolution).toBe('clear')
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: 'POST',
      body: JSON.stringify({ resolution: 'clear', reason: 'Current calibrated evidence is clear' }),
    })
  })

  it('opens a guarded benchmark-overfit hold with the operator identity', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const held = {
      ...review,
      original: {
        ...review.original,
        review_kind: 'benchmark_overfit',
        duplicate_of: null,
        reason: 'Deterministic benchmark-family routing',
      },
    }
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        review: held,
        agent_status: 'ath_pending_review',
        idempotent: false,
        reopened: true,
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await openAthReview(
      {
        agentId: review.agent_id,
        expectedSha256: 'ab'.repeat(32),
        expectedScoreCount: 3,
        reason: 'Deterministic benchmark-family routing',
      },
      'operator@example.com',
    )

    expect(result.agent_status).toBe('ath_pending_review')
    expect(result.reopened).toBe(true)
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/copy-reviews/${review.agent_id}/open`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          expected_sha256: 'ab'.repeat(32),
          expected_score_count: 3,
          reason: 'Deterministic benchmark-family routing',
        }),
      }),
    )
  })

  it('fetches the durable audit context for one ATH hold', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        review: {
          ...review,
          original: {
            ...review.original,
            review_kind: 'benchmark_overfit',
            duplicate_of: null,
            reason: 'Deterministic benchmark-family routing',
          },
        },
        agent_status: 'ath_pending_review',
        held_artifact_sha256: 'ab'.repeat(32),
        held_score_count: 3,
        previous_status: 'scored',
        opened_by: 'operator@example.com',
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchAthReview({ agentId: review.agent_id })

    expect(result.review.original.reason).toBe('Deterministic benchmark-family routing')
    expect(result.opened_by).toBe('operator@example.com')
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/copy-reviews/${review.agent_id}/audit`,
      expect.any(Object),
    )
  })

  it('searches resolved ATH holdings as precedents', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        items: [],
        count: 0,
        limit: 20,
        offset: 0,
        q: 'family compiler',
        resolution: 'all',
        review_kind: null,
        status: 'resolved',
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchAthPrecedents({ query: 'family compiler' }, 20, 0)

    expect(result.count).toBe(0)
    expect(result.q).toBe('family compiler')
    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/copy-reviews/precedents?status=resolved&limit=20&offset=0&q=family+compiler',
      expect.any(Object),
    )
  })

  it('inspects and retries one exact validation snapshot with operator attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const requestId = '11111111-1111-4111-8111-111111111111'
    const snapshot = 'ab'.repeat(32)
    const recovery = {
      recovery_id: requestId,
      agent_id: agentId,
      actor: 'operator@example.com',
      reason: 'Verified validator OOM',
      score_count: 0,
      bench_version: 2,
      expected_snapshot: snapshot,
      granted_validator_hotkeys: ['5Validator'],
      created_at: '2026-07-18T18:00:00Z',
    }
    const detail = {
      agent_id: agentId,
      miner_hotkey: '5Miner',
      agent_name: 'valid-agent',
      agent_version: 1,
      agent_status: 'evaluating',
      score_count: 0,
      quorum: 3,
      snapshot,
      automatic_retry_available: false,
      recovery_allowed: true,
      blocking_reason: null,
      withdrawal_allowed: true,
      withdrawal_blocking_reason: null,
      withdrawal: null,
      tickets: [],
      recoveries: [],
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(detail))
      .mockResolvedValueOnce(Response.json({ recovery, idempotent: false }))
    vi.stubGlobal('fetch', fetchMock)

    expect((await fetchValidationRetry({ agentId })).snapshot).toBe(snapshot)
    await retryValidation(
      { agentId, expectedSnapshot: snapshot, reason: 'Verified validator OOM' },
      'operator@example.com',
    )

    // The caller never supplies an idempotency key. It is derived from exactly
    // the fields the platform compares on replay, so re-issuing the same action
    // against the same state is still one request.
    const derivedRetryId = await deriveRequestId('validation-retry', [
      agentId,
      'operator@example.com',
      'Verified validator OOM',
      snapshot,
    ])
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/retry`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          request_id: derivedRetryId,
          expected_snapshot: snapshot,
          reason: 'Verified validator OOM',
          acknowledge_provider_outage: false,
        }),
      }),
    )

    // An acknowledged retry into a still-open provider outage says so on the
    // wire; the platform refuses it otherwise (ditto-subnet#2087).
    fetchMock.mockResolvedValueOnce(Response.json({ recovery, idempotent: false }))
    await retryValidation(
      {
        agentId,
        expectedSnapshot: snapshot,
        reason: 'Provider lane verified healthy',
        acknowledgeProviderOutage: true,
      },
      'operator@example.com',
    )
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/retry`,
      expect.objectContaining({
        body: JSON.stringify({
          request_id: await deriveRequestId('validation-retry', [
            agentId,
            'operator@example.com',
            'Provider lane verified healthy',
            snapshot,
          ]),
          expected_snapshot: snapshot,
          reason: 'Provider lane verified healthy',
          acknowledge_provider_outage: true,
        }),
      }),
    )

    // A distinct route fails closed on old Platform deployments.
    fetchMock.mockResolvedValueOnce(Response.json({ recovery, idempotent: false }))
    await retryValidation(
      {
        agentId,
        expectedSnapshot: snapshot,
        reason: 'Verified compatible host',
        targetValidatorHotkey: 'validator-3',
      },
      'operator@example.com',
    )
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/retry-targeted`,
      expect.objectContaining({
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          request_id: await deriveRequestId('validation-retry', [
            agentId, 'operator@example.com', 'Verified compatible host', snapshot, 'validator-3',
          ]),
          expected_snapshot: snapshot,
          reason: 'Verified compatible host',
          acknowledge_provider_outage: false,
          target_validator_hotkey: 'validator-3',
        }),
      }),
    )

    const withdrawal = {
      withdrawal_id: requestId,
      agent_id: agentId,
      bench_version: 2,
      actor: 'operator@example.com',
      reason: 'Three validator attempts exhausted their budget',
      expected_snapshot: snapshot,
      score_count: 0,
      created_at: '2026-07-18T18:00:00Z',
    }
    fetchMock.mockResolvedValueOnce(Response.json({ withdrawal, idempotent: false }))
    await withdrawValidation(
      {
        agentId,
        expectedSnapshot: snapshot,
        reason: withdrawal.reason,
        confirmation: 'REMOVE FROM VALIDATOR QUEUE',
      },
      'operator@example.com',
    )
    const derivedWithdrawId = await deriveRequestId('validation-withdraw', [
      agentId,
      'operator@example.com',
      withdrawal.reason,
      snapshot,
    ])
    // A withdrawal is a different action from a retry of the same agent by the
    // same operator, so the namespace keeps their keys apart.
    expect(derivedWithdrawId).not.toBe(derivedRetryId)
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/withdraw`,
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          request_id: derivedWithdrawId,
          expected_snapshot: snapshot,
          reason: withdrawal.reason,
          confirmation: 'REMOVE FROM VALIDATOR QUEUE',
        }),
      }),
    )
  })

  it('evicts live validator leases under its own confirmation and idempotency key', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '974832d2-bfd0-4f38-a0d6-518be0d2571d'
    const snapshot = 'cd'.repeat(32)
    const reason = 'Hung through three full leases with zero scores reported'
    const eviction = {
      eviction_id: '33333333-3333-4333-8333-333333333333',
      agent_id: agentId,
      bench_version: 7,
      actor: 'operator@example.com',
      reason,
      expected_snapshot: snapshot,
      score_count: 0,
      evicted_validator_hotkeys: ['5ValidatorA', '5ValidatorB'],
      created_at: '2026-07-27T18:00:00Z',
    }
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        eviction,
        evicted_leases: [
          {
            validator_hotkey: '5ValidatorA',
            slot_id: 'slot-1',
            bench_version: 7,
            issued_at: '2026-07-27T17:00:00Z',
            original_deadline: '2026-07-27T18:30:00Z',
            attempt_count: 9,
            audit_id: '44444444-4444-4444-8444-444444444444',
          },
          {
            validator_hotkey: '5ValidatorB',
            slot_id: 'slot-2',
            bench_version: 7,
            issued_at: '2026-07-27T17:05:00Z',
            original_deadline: '2026-07-27T18:35:00Z',
            attempt_count: 9,
            audit_id: '55555555-5555-4555-8555-555555555555',
          },
        ],
        freed_slots: 2,
        idempotent: false,
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await evictValidation(
      {
        agentId,
        expectedSnapshot: snapshot,
        reason,
        confirmation: 'EVICT LIVE VALIDATOR LEASES',
      },
      'operator@example.com',
    )

    expect(result.freed_slots).toBe(2)
    expect(result.eviction?.evicted_validator_hotkeys).toEqual([
      '5ValidatorA',
      '5ValidatorB',
    ])

    const derivedEvictId = await deriveRequestId('validation-evict', [
      agentId,
      'operator@example.com',
      reason,
      snapshot,
    ])
    // The platform stores both routes' request ids as the primary key of one
    // shared table, so an eviction must not derive the withdrawal's key: a
    // replay has to mean the same eviction, never a different action.
    expect(derivedEvictId).not.toBe(
      await deriveRequestId('validation-withdraw', [
        agentId,
        'operator@example.com',
        reason,
        snapshot,
      ]),
    )
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/evict`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          request_id: derivedEvictId,
          expected_snapshot: snapshot,
          reason,
          confirmation: 'EVICT LIVE VALIDATOR LEASES',
        }),
      }),
    )

    // The removal phrase never reaches the network from here.
    fetchMock.mockClear()
    await expect(
      evictValidation(
        {
          agentId,
          expectedSnapshot: snapshot,
          reason,
          confirmation: 'REMOVE FROM VALIDATOR QUEUE',
        },
        'operator@example.com',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('reinstates an evicted submission under a third phrase and a third namespace', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '974832d2-bfd0-4f38-a0d6-518be0d2571d'
    const snapshot = 'ef'.repeat(32)
    const reason =
      'source review found no hang primitives; the eviction was a capacity call'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        reinstatement: {
          reinstatement_id: '66666666-6666-4666-8666-666666666666',
          withdrawal_id: '33333333-3333-4333-8333-333333333333',
          agent_id: agentId,
          bench_version: 7,
          actor: 'operator@example.com',
          reason,
          expected_snapshot: snapshot,
          score_count: 0,
          retry_budget_snapshot: {
            attempts_used: 2,
            agent_infra_retry_grants: 4,
            max_agent_infra_retry_grants: 12,
            manual_retry_grants: 1,
            operator_recoveries: 1,
            max_operator_recoveries: 3,
          },
          created_at: '2026-07-27T19:00:00Z',
        },
        eviction: {
          eviction_id: '33333333-3333-4333-8333-333333333333',
          agent_id: agentId,
          bench_version: 7,
          actor: 'operator@example.com',
          reason: 'Hung through three full leases with zero scores reported',
          expected_snapshot: snapshot,
          score_count: 0,
          evicted_validator_hotkeys: ['5ValidatorA'],
          created_at: '2026-07-27T18:00:00Z',
          reinstated_at: '2026-07-27T19:00:00Z',
        },
        restored_bench_version: 7,
        idempotent: false,
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const result = await reinstateValidation(
      {
        agentId,
        expectedSnapshot: snapshot,
        reason,
        confirmation: 'REINSTATE TO VALIDATOR QUEUE',
      },
      'operator@example.com',
    )

    expect(result.restored_bench_version).toBe(7)
    // The eviction it reversed comes back resolved, not deleted.
    expect(result.eviction.reinstated_at).toBe('2026-07-27T19:00:00Z')
    // The budget the reversal did NOT touch, recorded on the audit row: the
    // per-agent no-fault bound is still 12 and four of them are still spent.
    expect(result.reinstatement.retry_budget_snapshot).toMatchObject({
      agent_infra_retry_grants: 4,
      max_agent_infra_retry_grants: 12,
      operator_recoveries: 1,
    })

    const derivedReinstateId = await deriveRequestId('validation-reinstate', [
      agentId,
      'operator@example.com',
      reason,
      snapshot,
    ])
    // Three actions, three namespaces. A reinstatement deriving the eviction's
    // key would collide with the very action it reverses, so re-sending a
    // reversal could be answered as a replay of the eviction that caused it.
    for (const namespace of ['validation-evict', 'validation-withdraw']) {
      expect(derivedReinstateId).not.toBe(
        await deriveRequestId(namespace, [
          agentId,
          'operator@example.com',
          reason,
          snapshot,
        ]),
      )
    }
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/reinstate`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          request_id: derivedReinstateId,
          expected_snapshot: snapshot,
          reason,
          confirmation: 'REINSTATE TO VALIDATOR QUEUE',
        }),
      }),
    )

    // Neither other phrase reaches the network from here.
    for (const confirmation of [
      'EVICT LIVE VALIDATOR LEASES',
      'REMOVE FROM VALIDATOR QUEUE',
    ]) {
      fetchMock.mockClear()
      await expect(
        reinstateValidation(
          { agentId, expectedSnapshot: snapshot, reason, confirmation },
          'operator@example.com',
        ),
      ).rejects.toThrow()
      expect(fetchMock).not.toHaveBeenCalled()
    }
  })

  it('inspects and replaces one validator score with exact concurrency guards', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const validatorHotkey = '5Validator'
    const requestId = '11111111-1111-4111-8111-111111111111'
    const snapshot = 'ab'.repeat(32)
    const detail = {
      agent_id: agentId,
      validator_hotkey: validatorHotkey,
      agent_status: 'scored',
      bench_version: 4,
      score_count: 3,
      quorum: 3,
      snapshot,
      run_id: 'run-123',
      composite: 0.488,
      ticket_status: 'scored',
      ticket_deadline: '2026-07-20T04:00:00Z',
      replacement_pending: false,
      replacement_queued: false,
      replacement_request_id: null,
      replacement_reason: null,
      replacement_actor: null,
      replacement_allowed: true,
      blocking_reason: null,
    }
    const replacement = {
      request_id: requestId,
      agent_id: agentId,
      validator_hotkey: validatorHotkey,
      original_run_id: 'run-123',
      bench_version: 4,
      replacement_deadline: '2026-07-20T05:30:00Z',
      preserved_score_count: 3,
      idempotent: false,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(detail))
      .mockResolvedValueOnce(Response.json(replacement))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchValidatorScoreReplacement({ agentId, validatorHotkey })).resolves.toEqual(
      detail,
    )
    await expect(
      replaceValidatorScore(
        {
          agentId,
          validatorHotkey,
          expectedSnapshot: snapshot,
          expectedRunId: 'run-123',
          reason: 'Verified validator relay failure corrupted this run',
        },
        'operator@example.com',
      ),
    ).resolves.toEqual(replacement)

    const derivedReplacementId = await deriveRequestId('score-replacement', [
      agentId,
      validatorHotkey,
      'operator@example.com',
      'Verified validator relay failure corrupted this run',
      snapshot,
      'run-123',
    ])
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/validators/${validatorHotkey}/replace-score`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          request_id: derivedReplacementId,
          expected_snapshot: snapshot,
          expected_run_id: 'run-123',
          reason: 'Verified validator relay failure corrupted this run',
        }),
      }),
    )
  })

  it('lists score outliers and releases a pending re-test ticket', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const validatorHotkey = '5Validator'
    const snapshot = 'ab'.repeat(32)
    const deadline = '2026-07-20T05:30:00Z'
    const outliers = {
      items: [{
        agent_id: agentId,
        agent_name: 'outlying-agent',
        miner_hotkey: '5Miner',
        agent_status: 'scored',
        bench_version: 4,
        snapshot,
        median_composite: 0.82,
        direction: 'low',
        outlier: { validator_hotkey: validatorHotkey, run_id: 'run-low', composite: 0.1 },
        peers: [
          { validator_hotkey: '5PeerA', run_id: 'run-a', composite: 0.82 },
          { validator_hotkey: '5PeerB', run_id: 'run-b', composite: 0.84 },
        ],
        deviation: 0.72,
        peer_spread: 0.02,
        ticket_status: 'issued',
        replacement_pending: true,
        replacement_queued: false,
        queue_position: null,
        replacement_deadline: deadline,
        replacement_allowed: false,
        blocking_reason: 'replacement ticket is already issued and pending a score',
        queue_allowed: false,
        queue_blocking_reason: 'replacement ticket is already issued and pending a score',
      }],
      count: 1,
      limit: 50,
      offset: 0,
      bench_version: 7,
    }
    const released = {
      request_id: '11111111-1111-4111-8111-111111111111',
      agent_id: agentId,
      validator_hotkey: validatorHotkey,
      status: 'scored',
      preserved_run_id: 'run-low',
      idempotent: false,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(outliers))
      .mockResolvedValueOnce(Response.json(released))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchScoreOutliers({ limit: 50, offset: 0 })).resolves.toEqual(outliers)
    await expect(releaseValidatorScoreRetest({
      agentId,
      validatorHotkey,
      expectedSnapshot: snapshot,
      expectedDeadline: deadline,
      reason: 'Validator evidence cleared and the ticket can be released',
    }, 'operator@example.com')).resolves.toEqual(released)
    const derivedReleaseId = await deriveRequestId('score-retest-release', [
      agentId,
      validatorHotkey,
      'operator@example.com',
      'Validator evidence cleared and the ticket can be released',
      snapshot,
      deadline,
    ])
    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/${agentId}/validators/${validatorHotkey}/release-ticket`,
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          request_id: derivedReleaseId,
          expected_snapshot: snapshot,
          expected_deadline: deadline,
          reason: 'Validator evidence cleared and the ticket can be released',
        }),
      }),
    )
  })

  it('reads a score-outlier list from a platform that does not report the era', async () => {
    // Backroom and the platform deploy separately, so Backroom can be live
    // against a build that predates the era-scoped scan. That list still has
    // to render — it just cannot be labelled with an era it never reported.
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(Response.json({ items: [], count: 0, limit: 50, offset: 0 })),
    )

    await expect(fetchScoreOutliers({ limit: 50, offset: 0 })).resolves.toMatchObject({
      count: 0,
      bench_version: null,
    })
  })

  it('queues exact score outliers for one validator in one audited request', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const validatorHotkey = '5Validator'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const requestId = '11111111-1111-4111-8111-111111111111'
    const snapshot = 'ab'.repeat(32)
    const queued = {
      validator_hotkey: validatorHotkey,
      activated: 0,
      queued: 1,
      idempotent: 0,
      skipped: 0,
      results: [{
        agent_id: agentId,
        request_id: requestId,
        status: 'queued',
        detail: null,
        queue_position: 1,
      }],
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(queued))
    vi.stubGlobal('fetch', fetchMock)

    await expect(queueValidatorScoreRetests({
      validatorHotkey,
      reason: 'Shared validator provider failure across these outliers',
      items: [{
        agentId,
        expectedSnapshot: snapshot,
        expectedRunId: 'run-low',
      }],
    }, 'operator@example.com')).resolves.toEqual(queued)
    // Derived per item exactly as the single replacement derives it, so the
    // same outlier queued twice is one request rather than two.
    const derivedQueueId = await deriveRequestId('score-replacement', [
      agentId,
      validatorHotkey,
      'operator@example.com',
      'Shared validator provider failure across these outliers',
      snapshot,
      'run-low',
    ])
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/validators/${validatorHotkey}/queue-score-retests`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          reason: 'Shared validator provider failure across these outliers',
          items: [{
            agent_id: agentId,
            request_id: derivedQueueId,
            expected_snapshot: snapshot,
            expected_run_id: 'run-low',
          }],
        }),
      }),
    )
  })

  it('previews and queues exact v9 contract mismatches with a distinct request id', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const validatorHotkey = '5Validator'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const snapshot = 'ab'.repeat(32)
    const preview = {
      items: [{
        agent_id: agentId,
        agent_name: 'shadow-agent',
        miner_hotkey: '5Miner',
        agent_status: 'evaluating',
        validator_hotkey: validatorHotkey,
        run_id: 'run-shadow',
        composite: 0.7,
        snapshot,
        observed_revision: 'v9-base-shadow-calibration-v1',
        observed_manifest_sha256: 'cd'.repeat(32),
        observed_rollout_mode: 'shadow',
        semantic_gate_factor_bps: 0,
        ticket_status: 'scored',
        replacement_pending: false,
        replacement_queued: false,
        queue_position: null,
        queue_allowed: true,
        queue_blocking_reason: null,
      }],
      count: 1,
      limit: 100,
      offset: 0,
      required_revision: 'v9-base-enforce-efficiency-v1',
      required_manifest_sha256: 'ef'.repeat(32),
      required_rollout_mode: 'enforce',
    }
    const queued = {
      validator_hotkey: validatorHotkey,
      activated: 0,
      queued: 1,
      idempotent: 0,
      skipped: 0,
      results: [{
        agent_id: agentId,
        request_id: '11111111-1111-4111-8111-111111111111',
        status: 'queued',
        detail: null,
        queue_position: 1,
      }],
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(preview))
      .mockResolvedValueOnce(Response.json(queued))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchV9ContractRetests({ limit: 100, offset: 0 })).resolves.toEqual(preview)
    await expect(queueValidatorScoreRetests({
      validatorHotkey,
      basis: 'v9_contract_mismatch',
      confirmation: 'QUEUE V9 CONTRACT RETESTS',
      reason: 'Replace obsolete signed v9 score evidence',
      items: [{ agentId, expectedSnapshot: snapshot, expectedRunId: 'run-shadow' }],
    }, 'operator@example.com')).resolves.toEqual(queued)
    const derivedQueueId = await deriveRequestId('score-replacement', [
      agentId,
      validatorHotkey,
      'v9_contract_mismatch',
      'operator@example.com',
      'Replace obsolete signed v9 score evidence',
      snapshot,
      'run-shadow',
    ])
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/v9-contract-retests?limit=100&offset=0',
      expect.any(Object),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      `https://platform-api.heyditto.ai/api/v1/admin/validation-retries/validators/${validatorHotkey}/queue-score-retests`,
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          reason: 'Replace obsolete signed v9 score evidence',
          basis: 'v9_contract_mismatch',
          confirmation: 'QUEUE V9 CONTRACT RETESTS',
          items: [{
            agent_id: agentId,
            request_id: derivedQueueId,
            expected_snapshot: snapshot,
            expected_run_id: 'run-shadow',
          }],
        }),
      }),
    )
  })

  it('inspects and rebuilds a stale benchmark contract with exact guards', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const detail = {
      agent_id: agentId,
      agent_name: 'stale-v3-agent',
      agent_status: 'evaluating',
      artifact_sha256: 'ab'.repeat(32),
      bench_version: 1,
      dataset_sha256: 'cd'.repeat(32),
      score_count: 0,
      screening_attempt_active: false,
      refresh_allowed: true,
      blocking_reason: null,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(detail))
      .mockResolvedValueOnce(Response.json({
        agent_id: agentId,
        agent_status: 'screening_failed',
        bench_version: 3,
        expired_ticket_count: 1,
      }))
    vi.stubGlobal('fetch', fetchMock)

    expect((await fetchBenchmarkContractRefresh({ agentId })).refresh_allowed).toBe(true)
    await refreshBenchmarkContract(
      {
        agentId,
        expectedSha256: detail.artifact_sha256,
        expectedBenchVersion: 3,
        expectedDatasetSha256: detail.dataset_sha256,
        expectedScoreCount: 0,
        reason: 'Confirmed generator and validator dataset drift',
      },
      'operator@example.com',
    )

    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screening-submissions/${agentId}/refresh-benchmark-contract`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          reason: 'Confirmed generator and validator dataset drift',
          expected_sha256: detail.artifact_sha256,
          expected_bench_version: 3,
          expected_dataset_sha256: detail.dataset_sha256,
          expected_score_count: 0,
        }),
      }),
    )
  })

  it('inspects and rebuilds only a stale screened image with exact guards', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const detail = {
      agent_id: agentId,
      agent_name: 'stale-image-agent',
      agent_status: 'evaluating',
      artifact_sha256: 'ab'.repeat(32),
      bench_version: 8,
      score_count: 0,
      screened_image_sha256: 'cd'.repeat(32),
      screened_image_upload_id: '22345678-1234-4234-8234-123456789012',
      screening_attempt_active: false,
      validator_ticket_active: true,
      rebuild_allowed: true,
      blocking_reason: null,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(detail))
      .mockResolvedValueOnce(Response.json({
        agent_id: agentId,
        agent_status: 'evaluating',
        bench_version: 8,
        expired_ticket_count: 3,
      }))
    vi.stubGlobal('fetch', fetchMock)

    expect((await fetchScreenedImageRebuild({ agentId })).rebuild_allowed).toBe(true)
    await rebuildScreenedImage(
      {
        agentId,
        expectedSha256: detail.artifact_sha256,
        expectedBenchVersion: 8,
        expectedScoreCount: 0,
        expectedImageSha256: detail.screened_image_sha256,
        expectedImageUploadId: detail.screened_image_upload_id,
        reason: 'Healthy validators reject this legacy image archive',
      },
      'operator@example.com',
    )

    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screening-submissions/${agentId}/rebuild-screened-image`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'X-Admin-Actor': 'operator@example.com' }),
        body: JSON.stringify({
          reason: 'Healthy validators reject this legacy image archive',
          expected_sha256: detail.artifact_sha256,
          expected_bench_version: 8,
          expected_score_count: 0,
          expected_image_sha256: detail.screened_image_sha256,
          expected_image_upload_id: detail.screened_image_upload_id,
        }),
      }),
    )
  })

  it('inspects and migrates a zero-score v2 contract with exact guards', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const detail = {
      agent_id: agentId,
      agent_name: 'legacy-v2-agent',
      agent_status: 'evaluating',
      artifact_sha256: 'ab'.repeat(32),
      source_bench_version: 2,
      target_bench_version: 3,
      source_dataset_sha256: 'cd'.repeat(32),
      target_dataset_sha256: null,
      source_score_count: 0,
      target_score_count: 0,
      screening_attempt_active: false,
      validator_run_active: false,
      migration_allowed: true,
      blocking_reason: null,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(detail))
      .mockResolvedValueOnce(Response.json({
        agent_id: agentId,
        agent_status: 'screening_failed',
        source_bench_version: 2,
        target_bench_version: 3,
        target_dataset_sha256: 'ef'.repeat(32),
        expired_ticket_count: 2,
      }))
    vi.stubGlobal('fetch', fetchMock)

    expect(
      (await fetchBenchmarkContractMigration({ agentId })).migration_allowed,
    ).toBe(true)
    await migrateBenchmarkContract(
      {
        agentId,
        expectedSha256: detail.artifact_sha256,
        expectedSourceDatasetSha256: detail.source_dataset_sha256,
        reason: 'Legacy zero-score artifact requires the v3 contract',
      },
      'operator@example.com',
    )

    expect(fetchMock).toHaveBeenLastCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/screening-submissions/${agentId}/migrate-benchmark-contract`,
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          'X-Admin-Actor': 'operator@example.com',
        }),
        body: JSON.stringify({
          reason: 'Legacy zero-score artifact requires the v3 contract',
          expected_sha256: detail.artifact_sha256,
          expected_source_bench_version: 2,
          expected_target_bench_version: 3,
          expected_source_dataset_sha256: detail.source_dataset_sha256,
          expected_source_score_count: 0,
          expected_target_score_count: 0,
        }),
      }),
    )
  })
})

describe('production score reads', () => {
  beforeEach(() => {
    process.env.DITTO_ADMIN_API_TOKEN = 'platform-admin-token'
  })

  const topAgentId = '11111111-1111-4111-8111-111111111111'
  const provisionalAgentId = '22222222-2222-4222-8222-222222222222'
  const supersededAgentId = '33333333-3333-4333-8333-333333333333'

  // The live #2105 shape: a newer generation whose canonical median beats its
  // owner's 15-seed representative, with no shared-seed evidence of its own.
  const retestDiagnosticPayload = {
    generated_at: '2026-09-22T23:51:00Z',
    agent_id: provisionalAgentId,
    agent_status: 'scored',
    active_bench_version: 13,
    canonical_composite: 0.54072,
    official_composite: 0.54072,
    owner_representative_id: topAgentId,
    family: [
      {
        agent_id: provisionalAgentId,
        canonical_composite: 0.54072,
        official_composite: 0.54072,
        representative: false,
        effective_composite: 0.54072,
        canonical_sample_count: 3,
        completed_wave_depth: 0,
        first_seen: '2026-09-22T22:51:00Z',
      },
      {
        agent_id: topAgentId,
        canonical_composite: 0.479032,
        official_composite: 0.5965,
        representative: true,
        effective_composite: 0.5965,
        canonical_sample_count: 3,
        completed_wave_depth: 15,
        first_seen: '2026-09-12T23:51:00Z',
      },
    ],
    raw_confirmation_seeds: ['9223372036854775001'],
    folded_confirmation_seeds: [],
    in_raw_wave: false,
    in_emission_set: false,
    in_retest_cohort: true,
    is_same_owner_challenger: true,
    cohort_position: 7,
    cohort_size: 7,
    configured_cohort_size: 5,
    eligibility_mode: 'fixed',
    eligibility_z: 1.64,
    configured_max_size: 25,
    ticket_status_counts: { issued: 1, scored: 2 },
    active_ticket_count: 1,
    seed_anchor_champion_id: topAgentId,
    seed_anchor_block: 123456,
    seed_anchor_pinned: true,
    admission_reason: 'same_owner_challenger',
    ledger_eligible: true,
    canonical_sample_count: 3,
    completed_wave_depth: 0,
    official_sample_count: 3,
    raw_confirmation_depth: 1,
    confirmation_seed_floor: 8,
    confirmation_seed_cap: 10,
    confirmation_seed_target: 9,
    composite_stderr: 0.01,
    aggregate_mode: 'fleet_ready',
    wave_membership: 'participants',
    owner_key: 'owner:gryffindor',
    representative_canonical_composite: 0.479032,
    representative_official_composite: 0.5965,
    representative_margin: 0.05578,
    representative_selection: 'official_composite',
    cohort_cutoff: {
      agent_id: topAgentId,
      composite: 0.30444,
      gap: -0.23628,
      tie_band: 0,
      within_tie_band: true,
    },
    emission_cutoff: {
      agent_id: topAgentId,
      composite: 0.30444,
      gap: -0.23628,
      tie_band: 0,
      within_tie_band: true,
    },
    claim: {
      lane_enabled: true,
      latest_block: 1000,
      champion_agent_id: topAgentId,
      champion_crown_block: 900,
      scheduled_round: false,
      spare_capacity_window: false,
      idle_retests_enabled: false,
      in_catchup_set: true,
      route_priority: 'catchup',
      route_position: 2,
      pending_seed_count: 2,
      claimable_seed_available: true,
      live_lease_count: 0,
      newer_canonical_work_pending: false,
      least_covered_admitted: true,
      void_rerun_seed_count: 0,
      void_rerun_claimable: false,
      provider_outage_active: false,
      provider_gate_closed: false,
      retest_mode: 'continual' as const,
      season_duel_seed_count: null,
      season_duel_anchor_champion_id: null,
      season_duel_held_seed_count: null,
      wave_cadence_tempos: 0,
      wave_seeds_per_window: null,
      wave_window_epoch: null,
      wave_next_window_epoch: null,
      wave_window_start: null,
      wave_window_opened_seed_count: null,
      wave_growth_paused: false,
      decision: 'claimable',
    },
    latest_ticket_status: 'issued',
    latest_ticket_validator_hotkey: '5Validator1',
    latest_ticket_updated_at: '2026-09-22T23:40:00Z',
    latest_ticket_failure_reason: null,
    terminal_ticket_count: 2,
    latest_confirmation_composite: 0.5412,
    latest_confirmation_recorded_at: '2026-09-22T23:45:00Z',
    retest_samples: [{
      validator_hotkey: '5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb',
      seed: '9223372036854775000',
      composite: 0.651813,
      run_id: 'fd227604',
      accepted_at: '2026-09-22T23:45:00Z',
      grant_id: '33c2b609-0000-4000-8000-000000000000',
      chat_requests: 3861,
      failed_requests: 2127,
      failure_codes: [{ terminal_error_code: 'upstream_http_402', count: 2127 }],
      void_generation: 0,
      voided: false,
    }],
  }

  it('reads exact retest admission and preserves int63 seed strings', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json(retestDiagnosticPayload))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchContinualRetestDiagnostic({ agentId: provisionalAgentId })
    // A platform that predates the season-expiry fields still parses: they
    // default to empty/null rather than failing the read.
    expect(result).toEqual({
      ...retestDiagnosticPayload,
      score_dueling_season_ids: [],
      window_dueling_season_ids: [],
      in_window_score_count: null,
      last_valid_composite: null,
      season_retest: null,
      in_current_pin: null,
    })
    expect(result.raw_confirmation_seeds).toEqual(['9223372036854775001'])
    // Suppressed by its owner's deeper evidence while outscoring the cutoff it
    // sits behind: a structural exclusion, not a score it failed to reach.
    expect(result.representative_margin).toBeGreaterThan(0)
    expect(result.cohort_cutoff.gap).toBeLessThan(0)
    expect(result.claim?.decision).toBe('claimable')
    // Outstanding work is a count. No seed value may reach the claim payload.
    expect(JSON.stringify(result.claim)).not.toContain('9223372036854775')
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/agents/${provisionalAgentId}/continual-retest-diagnostic`,
      expect.anything(),
    )
  })

  it('reads an expired dueling season as its own admission reason', async () => {
    // SN-466: logan v15 after season 26103 opened. The quorum aged out of the
    // two-season window by design; the read names the seasons on both sides.
    const payload = {
      ...retestDiagnosticPayload,
      canonical_composite: null,
      official_composite: null,
      in_retest_cohort: false,
      is_same_owner_challenger: false,
      admission_reason: 'expired_dueling_season',
      ledger_eligible: false,
      score_dueling_season_ids: ['87a46084-1664-4dbe-bc56-6fb8d3f57200'],
      window_dueling_season_ids: [
        '428a8bc5-b002-4af4-91e4-964cb83128f4',
        '5b1c5a3e-0d0e-4a52-9a0c-3d1b8f0c2a10',
      ],
      in_window_score_count: 0,
      last_valid_composite: 0.960714,
      in_current_pin: true,
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(payload)))

    const result = await fetchContinualRetestDiagnostic({ agentId: provisionalAgentId })
    expect(result.admission_reason).toBe('expired_dueling_season')
    expect(result.score_dueling_season_ids).toEqual(['87a46084-1664-4dbe-bc56-6fb8d3f57200'])
    expect(result.in_window_score_count).toBe(0)
    expect(result.last_valid_composite).toBe(0.960714)
    expect(result.in_current_pin).toBe(true)
  })

  it('reads void re-run debt on an agent outside the cohort', async () => {
    const payload = {
      ...retestDiagnosticPayload,
      in_retest_cohort: false,
      admission_reason: 'outside_cohort',
      claim: {
        ...retestDiagnosticPayload.claim,
        in_catchup_set: false,
        route_priority: 'void_rerun',
        void_rerun_seed_count: 2,
        void_rerun_claimable: false,
        provider_outage_active: true,
        provider_gate_closed: true,
        decision: 'provider_outage',
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(payload)))

    const result = await fetchContinualRetestDiagnostic({ agentId: provisionalAgentId })
    expect(result.claim).toMatchObject({
      route_priority: 'void_rerun',
      void_rerun_seed_count: 2,
      provider_outage_active: true,
      decision: 'provider_outage',
    })
  })

  it('still reads a retest diagnostic from a platform without the newer fields', async () => {
    const { claim, cohort_cutoff, emission_cutoff, ...legacy } = retestDiagnosticPayload
    void claim
    void cohort_cutoff
    void emission_cutoff
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({
      ...legacy,
      family: legacy.family.map(({ agent_id, canonical_composite, official_composite, representative }) => ({
        agent_id, canonical_composite, official_composite, representative,
      })),
    })))

    const result = await fetchContinualRetestDiagnostic({ agentId: provisionalAgentId })
    expect(result.claim).toBeNull()
    expect(result.cohort_cutoff).toEqual({
      agent_id: null,
      composite: null,
      gap: null,
      tie_band: null,
      within_tie_band: null,
    })
    expect(result.family[0].completed_wave_depth).toBe(0)
    expect(result.family[0].first_seen).toBeNull()
  })

  const breakdown = {
    formula:
      '(0.5 * tool_mean + 0.5 * memory_mean) * benchmark_quality_multiplier * token_efficiency_multiplier',
    tool_weight: 0.5,
    memory_weight: 0.5,
    base_accuracy: 0.957,
    benchmark_quality_multiplier: 1,
    pre_token_composite: 0.957,
    token_efficiency_multiplier: 1,
    token_penalty: 0,
    maximum_token_penalty: 0.1,
    final_composite: 0.957,
  }

  const topEntry = {
    rank: 1,
    finalized: true,
    score_count: 3,
    score_quorum: 3,
    agent_id: topAgentId,
    agent_name: 'apex-agent',
    agent_version: 4,
    miner_hotkey: '5TopMiner',
    miner_uid: 12,
    registered: true,
    emission_eligible: true,
    composite: 0.957,
    raw_composite: 0.965,
    composite_stderr: 0.003,
    settled_composite: null,
    rollout_composite: null,
    rollout_score_count: null,
    tool_mean: 0.981,
    memory_mean: 0.933,
    first_seen: '2026-07-01T00:00:00Z',
    median_ms: 2100,
    n: 40,
    eligible: true,
    bench_version: 7,
    dataset_sha256: 'ab'.repeat(32),
    composite_breakdown: breakdown,
    history: [0.91, 0.957],
    case_results: [{ category: 'web_search', kind: 'tool', score: 1 }],
  }

  const provisionalEntry = {
    rank: 2,
    finalized: false,
    score_count: 1,
    score_quorum: 3,
    agent_id: provisionalAgentId,
    agent_name: 'challenger-agent',
    agent_version: 1,
    miner_hotkey: '5NewMiner',
    miner_uid: null,
    registered: null,
    emission_eligible: false,
    composite: 0.948,
    raw_composite: null,
    composite_stderr: null,
    settled_composite: null,
    rollout_composite: null,
    rollout_score_count: null,
    tool_mean: 0.97,
    memory_mean: 0.926,
    first_seen: '2026-07-20T00:00:00Z',
    median_ms: 2450,
    n: 40,
    eligible: true,
    bench_version: 7,
    dataset_sha256: 'cd'.repeat(32),
    composite_breakdown: null,
    history: null,
  }

  const emissions = {
    margin: 0.02,
    dethrone_z: 1.64,
    band_decay_min_bench_version: 5,
    band_decay_start_composite: 0.9,
    band_decay_rate: 12,
    champion_share: 0.6,
    rank_shares: [0.6, 0.2, 0.1, 0.06, 0.04],
    tail_size: 4,
    champion_agent_id: topAgentId,
    champion_miner_hotkey: '5TopMiner',
    raw_leader_agent_id: topAgentId,
    raw_leader_miner_hotkey: '5TopMiner',
    raw_leader_decision: {
      challenger_lead: 0,
      required_lead: 0.011,
      margin_lead: 0.011,
      statistical_lead: 0.005,
      method: 'paired',
      dethrones: false,
    },
    recipients: [
      {
        role: 'champion',
        agent_id: topAgentId,
        miner_hotkey: '5TopMiner',
        raw_rank: 1,
        share_of_miner_pool: 0.6,
        shared_seed_confirmations: 7,
      },
    ],
    fleet: null,
  }

  const leaderboard = {
    generated_at: '2026-07-23T00:00:00Z',
    count: 2,
    current_bench_version: 7,
    active_bench_version: 7,
    desired_bench_version: 7,
    available_bench_versions: [7, 6, 5, 4, 3, 2],
    selection_mode: 'authoritative',
    entries: [topEntry, provisionalEntry],
    emissions,
  }

  function scoreRow(overrides: Record<string, unknown>) {
    return {
      validator_hotkey: '5ValA',
      composite: 0.957,
      tool_mean: 0.981,
      memory_mean: 0.933,
      raw_composite: 0.965,
      composite_breakdown: null,
      median_ms: 2100,
      n: 40,
      bench_version: 7,
      seed: 424242,
      run_id: 'run-a7',
      ticket_deadline: '2026-07-22T00:00:00Z',
      generated_at: '2026-07-21T00:00:00Z',
      transform_robustness: 0.9,
      audit_case_count: 8,
      transcript_sha256: 'aa'.repeat(32),
      signature: 'f0'.repeat(64),
      ...overrides,
    }
  }

  const agentScores = {
    agent_id: topAgentId,
    miner_hotkey: '5TopMiner',
    status: 'scored',
    quorum: 3,
    score_count: 6,
    median_composite: 0.957,
    dataset_seed: 987654321,
    dataset_sha256: 'cd'.repeat(32),
    dataset_run_size: 'full',
    dataset_seed_block: 123456,
    dataset_seed_block_hash: 'ef'.repeat(32),
    scores: [
      scoreRow({ validator_hotkey: '5ValA', composite: 0.91, bench_version: 6, seed: 111, run_id: 'run-a6', generated_at: '2026-07-10T00:00:00Z' }),
      scoreRow({ validator_hotkey: '5ValB', composite: 0.92, bench_version: 6, seed: 111, run_id: 'run-b6', generated_at: '2026-07-10T01:00:00Z' }),
      scoreRow({ validator_hotkey: '5ValC', composite: 0.9, bench_version: 6, seed: 111, run_id: 'run-c6', generated_at: '2026-07-10T02:00:00Z' }),
      scoreRow({ validator_hotkey: '5ValA', composite: 0.957, seed: 424242, run_id: 'run-a7' }),
      scoreRow({ validator_hotkey: '5ValB', composite: 0.955, seed: 424242, run_id: 'run-b7', generated_at: '2026-07-21T01:00:00Z' }),
      scoreRow({ validator_hotkey: '5ValC', composite: 0.96, seed: 424242, run_id: 'run-c7', generated_at: '2026-07-21T02:00:00Z' }),
    ],
    generated_at: '2026-07-23T00:00:00Z',
  }

  // Bench v13+ rows carry the run-level gate verdict (#1852); aggregates only.
  function gateEvidence(overrides: Record<string, unknown> = {}) {
    return {
      bench_version: 13,
      posture: 'shadow',
      catalog_gate: {
        posture: 'shadow',
        tool_cases: 2,
        attributed_cases: 2,
        catalog_absent_cases: 1,
        catalog_suppression_rate: 0.5,
        restraint_without_offer: 1,
        swallowed_model_call: 1,
        attribution_coverage_bps: 10000,
      },
      claim_provenance: null,
      twin_post_pass: {
        posture: 'observe',
        rule_requested: 'concordant_zero',
        rule: 'concordant_zero',
        twin_groups: 1,
        twin_groups_concordant: 1,
        counterfactual_pairs: 1,
        counterfactual_insensitive: 1,
        cases_affected: 3,
        cases_affected_share: 0.6,
      },
      inference_cost: null,
      catalog_suppression_rate: 0.5,
      flagged_case_count: 4,
      flagged_case_share: 0.75,
      gate_counts: { answer_in_prompt: 1, restraint_without_offer: 2 },
      ...overrides,
    }
  }

  const gatedAgentScores = {
    ...agentScores,
    score_count: 9,
    scores: [
      ...agentScores.scores,
      scoreRow({ validator_hotkey: '5ValA', composite: 0.87, bench_version: 13, seed: 999, run_id: 'run-a13', generated_at: '2026-09-13T00:00:00Z', gate_evidence: gateEvidence() }),
      scoreRow({ validator_hotkey: '5ValB', composite: 0.88, bench_version: 13, seed: 999, run_id: 'run-b13', generated_at: '2026-09-13T01:00:00Z', gate_evidence: gateEvidence({ flagged_case_count: 1, flagged_case_share: 0.25 }) }),
      // A v13 row from a scorer that emitted no gate telemetry.
      scoreRow({ validator_hotkey: '5ValC', composite: 0.86, bench_version: 13, seed: 999, run_id: 'run-c13', generated_at: '2026-09-13T02:00:00Z', gate_evidence: null }),
    ],
  }

  it('reads the public leaderboard when no admin token is configured', async () => {
    delete process.env.DITTO_ADMIN_API_TOKEN
    const fetchMock = vi.fn().mockResolvedValue(Response.json(leaderboard))
    vi.stubGlobal('fetch', fetchMock)

    const page = await fetchScoreLeaderboard({ status: 'finalized', limit: 1, offset: 0 })

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/public/leaderboard',
      expect.objectContaining({ method: 'GET' }),
    )
    const headers = (fetchMock.mock.calls[0]?.[1] as { headers: Record<string, string> }).headers
    expect(headers).not.toHaveProperty('Authorization')
    expect(page.count).toBe(1)
    expect(page.entries).toHaveLength(1)
    expect(page.entries[0]).toMatchObject({
      rank: 1,
      agent_id: topAgentId,
      composite: 0.957,
      emission_eligible: true,
    })
    // Heavy per-case payloads are stripped for compact MCP responses.
    expect(page.entries[0]).not.toHaveProperty('case_results')
    expect(page.emissions).toMatchObject({
      champion_agent_id: topAgentId,
      raw_leader_decision: { required_lead: 0.011, dethrones: false },
      recipients: [{ shared_seed_confirmations: 7 }],
    })
  })

  // #2911: the clean-board fields survive the read instead of being stripped.
  it('keeps the clean-board emission fields', async () => {
    delete process.env.DITTO_ADMIN_API_TOKEN
    const [crowned] = emissions.recipients
    const enforced = {
      ...leaderboard,
      emissions: {
        ...emissions,
        clean_board_mode: 'enforce',
        clean_board_required_protocol: 36,
        unattested_burn_share: 0.07,
        recipients: [
          { ...crowned, attested: true },
          {
            ...crowned,
            role: 'tail',
            agent_id: provisionalAgentId,
            miner_hotkey: '5NewMiner',
            raw_rank: 2,
            share_of_miner_pool: 0.14,
            attested: false,
            unpaid_fraction: 0.5,
            paid_fraction: 0.5,
          },
        ],
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(enforced)))

    const page = await fetchScoreLeaderboard({ status: 'finalized', limit: 1, offset: 0 })

    expect(page.emissions).toMatchObject({
      clean_board_mode: 'enforce',
      clean_board_required_protocol: 36,
      unattested_burn_share: 0.07,
      recipients: [
        { agent_id: topAgentId, attested: true },
        { agent_id: provisionalAgentId, attested: false, unpaid_fraction: 0.5, paid_fraction: 0.5 },
      ],
    })
    // Absent fields stay absent: absent unpaid/paid fractions mean 0 and 1.
    expect(page.emissions?.recipients[0]).not.toHaveProperty('paid_fraction')
  })

  // #2981: a score-ceiling joint crown failed every leaderboard read, and an
  // unpaid provisional incumbent read as paid.
  it('relays a joint crown and an unpaid recipient', async () => {
    delete process.env.DITTO_ADMIN_API_TOKEN
    const [crowned] = emissions.recipients
    const joint = {
      ...leaderboard,
      emissions: {
        ...emissions,
        allocation_mode: 'score_ceiling_pool',
        score_ceiling_pool_size: 2,
        recipients: [
          { ...crowned, role: 'joint_champion', share_of_miner_pool: 0.3, paid: false },
          {
            ...crowned,
            role: 'joint_champion',
            agent_id: provisionalAgentId,
            miner_hotkey: '5NewMiner',
            raw_rank: 2,
            share_of_miner_pool: 0.3,
          },
        ],
      },
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(joint)))

    const page = await fetchScoreLeaderboard({ status: 'finalized', limit: 1, offset: 0 })

    expect(page.emissions).toMatchObject({
      allocation_mode: 'score_ceiling_pool',
      score_ceiling_pool_size: 2,
      recipients: [
        { role: 'joint_champion', agent_id: topAgentId, paid: false },
        { role: 'joint_champion', agent_id: provisionalAgentId, paid: true },
      ],
    })
  })

  // #2079 follow-up: #2098 named the board's scoring and emission versions.
  // An operator asked why the newer one is not paying needs both, plus
  // Platform's own sentence for the gates still holding emissions.
  it('relays the scoring and emission versions with the rollout promotion gates', async () => {
    delete process.env.DITTO_ADMIN_API_TOKEN
    const requirement =
      'Bench v13 scoring is in progress; Bench v12 still controls emissions. ' +
      'Emission authority moves to v13 only once the first 5 inherited ' +
      'priority-cohort positions each hold a complete 3-score v13 quorum.'
    const rolling = {
      ...leaderboard,
      current_bench_version: 13,
      scoring_bench_version: 13,
      emission_bench_version: 12,
      active_bench_version: 12,
      desired_bench_version: 13,
    }
    const rollout = {
      active_version: 12,
      desired_version: 13,
      status: 'collecting',
      promotion_pending: true,
      promotion_requirement: requirement,
      priority_cohort_size: 5,
      priority_cohort_ready_count: 3,
      ranked_quorum_agents: 2,
      min_ranked_quorum_agents: 5,
      members: [],
    }
    const fetchMock = vi.fn(async (url: string) =>
      Response.json(url.endsWith('/api/v1/public/bench/rollout') ? rollout : rolling),
    )
    vi.stubGlobal('fetch', fetchMock)

    const page = await fetchScoreLeaderboard({ status: 'all', limit: 2, offset: 0 })

    expect(page.scoring_bench_version).toBe(13)
    expect(page.emission_bench_version).toBe(12)
    expect(page.current_bench_version).toBe(13)
    expect(page.active_bench_version).toBe(12)
    expect(page.rollout_promotion).toEqual({
      active_version: 12,
      desired_version: 13,
      status: 'collecting',
      promotion_pending: true,
      promotion_requirement: requirement,
      priority_cohort_size: 5,
      priority_cohort_ready_count: 3,
      ranked_quorum_agents: 2,
      min_ranked_quorum_agents: 5,
    })
  })

  it('still reads a board from a Platform that predates these fields', async () => {
    // One release unit, two non-atomic deploys: an older Platform omits the
    // #2098 names and the promotion keys, and a rollout read that fails must
    // not fail the board an operator asked for.
    delete process.env.DITTO_ADMIN_API_TOKEN
    const olderRollout = { active_version: 7, desired_version: 7, status: 'inactive' }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        Response.json(url.endsWith('/api/v1/public/bench/rollout') ? olderRollout : leaderboard),
      ),
    )
    const page = await fetchScoreLeaderboard({ status: 'all', limit: 2, offset: 0 })
    expect(page.scoring_bench_version).toBeNull()
    expect(page.emission_bench_version).toBeNull()
    expect(page.active_bench_version).toBe(7)
    expect(page.rollout_promotion).toMatchObject({
      status: 'inactive',
      promotion_pending: null,
      promotion_requirement: null,
      priority_cohort_ready_count: null,
    })

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url.endsWith('/api/v1/public/bench/rollout')
          ? new Response('upstream unavailable', { status: 503 })
          : Response.json(leaderboard),
      ),
    )
    const degraded = await fetchScoreLeaderboard({ status: 'all', limit: 2, offset: 0 })
    expect(degraded.rollout_promotion).toBeNull()
    expect(degraded.entries).toHaveLength(2)
  })

  it('filters provisional entries and forwards a historical bench version', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'platform-admin-token'
    const historical = {
      ...leaderboard,
      selection_mode: 'historical',
      current_bench_version: 6,
      emissions: null,
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(historical))
    vi.stubGlobal('fetch', fetchMock)

    const page = await fetchScoreLeaderboard({ benchVersion: 6, status: 'provisional' })

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/leaderboard?bench_version=6',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(page.count).toBe(1)
    expect(page.entries[0]).toMatchObject({ agent_id: provisionalAgentId, finalized: false })
    expect(page.emissions).toBeNull()
  })

  it('reads stored names from the admin leaderboard when a token is configured', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json(leaderboard))
    vi.stubGlobal('fetch', fetchMock)

    await fetchScoreLeaderboard({ status: 'all', limit: 1, offset: 0 })

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/admin/leaderboard',
      expect.objectContaining({ method: 'GET' }),
    )
    const headers = (fetchMock.mock.calls[0]?.[1] as { headers: Record<string, string> }).headers
    expect(headers.Authorization).toBe('Bearer platform-admin-token')
  })

  it('resolves a miner hotkey to its leaderboard submission with rank context', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'platform-admin-token'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(Response.json(agentScores))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ minerHotkey: '5TopMiner' })

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      `https://platform-api.heyditto.ai/api/v1/public/agent/${topAgentId}/scores`,
      expect.objectContaining({ method: 'GET' }),
    )
    expect(detail).toMatchObject({
      agent_id: topAgentId,
      selected_bench_version: 7,
      selected_bench_version_source: 'active',
      score_count: 3,
      total_score_count: 6,
      median_composite: 0.957,
      // The fixture is an older Platform that names no version for its
      // aggregate, so the v7 median is recomputed here and labeled as such.
      median_composite_authority: 'per_benchmark_statistic',
      active_bench_version: 7,
      leaderboard: { rank: 1, emission_eligible: true },
    })
    expect(detail.scores).toHaveLength(3)
    expect(detail.scores[0]).toMatchObject({
      validator_hotkey: '5ValA',
      // Seeds are normalised to exact decimal strings, small ones included, so
      // the field has one type regardless of magnitude.
      seed: '424242',
      bench_version: 7,
    })
    expect(detail.other_bench_versions).toHaveLength(1)
    expect(detail.other_bench_versions[0]).toMatchObject({
      bench_version: 6,
      score_count: 3,
      quorum_reached: true,
      median_composite: 0.91,
      median_composite_authority: 'per_benchmark_statistic',
    })
  })

  it('returns null leaderboard context for a submission that is not the board row', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(
        Response.json({ ...agentScores, agent_id: supersededAgentId }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: supersededAgentId })

    expect(detail.leaderboard).toBeNull()
    expect(detail.median_composite).toBe(0.957)
  })

  // Regression: production agent e00296b3 (dominator-4) on 2026-07-27. It held
  // 1 of 3 accepted scores — list_stuck_submissions reported score_count 1 and
  // ticket_states {"scored": 1} for it at the same moment — and get_agent_scores
  // answered with the bare error "no public scores for this agent", which reads
  // identically to an unknown agent id and to an agent with zero scores. The
  // platform is not at fault: /agent/{id}/scores is the SETTLED record and 404s
  // by design, while /agent/{id}/pipeline publishes exactly these pre-quorum
  // scores. Backroom was reading only the first surface.
  const PROVISIONAL_SEED = '6211616870656561578'

  const pipeline = {
    generated_at: '2026-07-27T21:00:00Z',
    agent_id: provisionalAgentId,
    status: 'evaluating',
    active_bench_version: 7,
    score_bench_version: 7,
    score_count: 1,
    quorum: 3,
    score_floor: 0.9,
    provisional_scores: [
      {
        composite: 0.948,
        raw_composite: 0.951,
        token_usage: { total: 12345 },
        token_efficiency: { penalty: 0 },
        composite_breakdown: breakdown,
        seed: PROVISIONAL_SEED,
        run_size: 'full',
        bench_version: 7,
        datagen_version: 'v1.2.3',
        seed_source: 'on_chain',
        dataset_sha256: 'cd'.repeat(32),
        accepted_at: '2026-07-27T18:30:00Z',
        reproduction_command: 'dittobench-datagen ...',
        verification_command: 'dittobench-datagen ... --sha-only',
        case_results: [{ case_id: 'c1', passed: true }],
        transcript_sha256: 'bb'.repeat(32),
      },
    ],
    confirmation_scores: [],
    final_composite: null,
    screening_attempts: [],
    validation_attempts: [
      { validator_hotkey: '5ValA', status: 'scored', bench_version: 7 },
    ],
    dispute: null,
  }

  function notFound(detail: string) {
    return Response.json({ detail }, { status: 404 })
  }

  it('answers a below-quorum submission with its provisional scores, not an error', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(notFound('no public scores for this agent'))
      .mockResolvedValueOnce(Response.json(pipeline))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: provisionalAgentId })

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/leaderboard',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      `https://platform-api.heyditto.ai/api/v1/public/agent/${provisionalAgentId}/pipeline`,
      expect.objectContaining({ method: 'GET' }),
    )
    // Board names use the admin projection; scores/pipeline stay public GETs.
    const headers = fetchMock.mock.calls.map(
      (call) => (call[1] as { headers: Record<string, string> }).headers,
    )
    expect(headers[0]).toMatchObject({ Authorization: 'Bearer platform-admin-token' })
    expect(headers.slice(1).every((header) => !('Authorization' in header))).toBe(true)
    expect(fetchMock.mock.calls.every((call) => call[1].method === 'GET')).toBe(true)

    expect(detail).toMatchObject({
      agent_id: provisionalAgentId,
      status: 'evaluating',
      finalized: false,
      score_count: 1,
      quorum: 3,
      // No canonical aggregate exists below quorum, and Backroom does not
      // manufacture one from a single score.
      median_composite: null,
      // The pin is published with the settled record, not derived from a row.
      dataset_seed: null,
      dataset_sha256: null,
    })
    // The accepted score that DOES exist, with its exact 64-bit seed.
    expect(detail.scores).toHaveLength(1)
    expect(detail.scores[0]).toMatchObject({
      composite: 0.948,
      seed: PROVISIONAL_SEED,
      bench_version: 7,
      generated_at: '2026-07-27T18:30:00Z',
      transcript_sha256: 'bb'.repeat(32),
      // Withheld by the platform before quorum: not published yet, never
      // "no validator scored it", and never inferred from a scored ticket.
      validator_hotkey: null,
      tool_mean: null,
      memory_mean: null,
      run_id: null,
    })
    expect(JSON.parse(JSON.stringify(detail)).scores[0].seed).toBe(PROVISIONAL_SEED)
    // Leaderboard context still answers "provisional where, exactly".
    expect(detail.leaderboard).toMatchObject({ finalized: false, score_count: 1 })
    expect(detail.active_bench_version).toBe(7)
    expect(detail).toMatchObject({
      selected_bench_version: 7,
      selected_bench_version_source: 'active',
      selected_quorum_reached: false,
      median_composite_authority: null,
      total_score_count: 1,
      other_bench_versions: [],
    })
  })

  it('marks a settled submission finalized on the same field', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(Response.json(agentScores))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: topAgentId })

    // The settled record is served from the settled endpoint alone: no
    // pipeline round-trip, and the strict per-validator contract is unchanged.
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(detail.finalized).toBe(true)
    expect(detail.median_composite).toBe(0.957)
    expect(detail.scores[0]).toMatchObject({ validator_hotkey: '5ValA', run_id: 'run-a7' })
  })

  it('reports a below-quorum submission with no accepted score at all', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(notFound('no public scores for this agent'))
      .mockResolvedValueOnce(
        Response.json({ ...pipeline, score_count: 0, provisional_scores: [] }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: provisionalAgentId })

    expect(detail).toMatchObject({ finalized: false, score_count: 0 })
    expect(detail.scores).toEqual([])
  })

  it('reads a provisional submission that holds no leaderboard row', async () => {
    // The board's provisional overlay is one row per emission owner and drops
    // an owner that already holds a finalized row, so a real below-quorum
    // submission is often absent from it. The pre-quorum surface is keyed by
    // agent id and publishes no miner hotkey, so that field is null rather than
    // guessed.
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(notFound('no public scores for this agent'))
      .mockResolvedValueOnce(
        Response.json({ ...pipeline, agent_id: supersededAgentId }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: supersededAgentId })

    expect(detail.leaderboard).toBeNull()
    expect(detail.miner_hotkey).toBeNull()
    expect(detail.finalized).toBe(false)
    expect(detail.scores).toHaveLength(1)
  })

  it('separates an unknown agent id from a provisional one', async () => {
    const unknownAgentId = '44444444-4444-4444-8444-444444444444'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(notFound('no public scores for this agent'))
      .mockResolvedValueOnce(notFound('submission not found'))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchAgentScores({ agentId: unknownAgentId })).rejects.toThrow(
      /No submission exists with agent id 44444444/,
    )
  })

  it('does not swallow a public-ledger failure that is not a 404', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(Response.json({ detail: 'upstream exploded' }, { status: 503 }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchAgentScores({ agentId: provisionalAgentId })).rejects.toThrow(
      /upstream exploded/,
    )
    // A 503 is not "still evaluating": no pipeline fallback masks it.
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  // SN-348. Production agent 842c28de (Sniper) on the v13 board: Platform
  // returned three v12 rows and three v13 rows with one pooled
  // median_composite 0.5449585 and score_count 6, and get_agent_scores relayed
  // both beside active_bench_version 13. The real v13 median is 0.133823.
  // TeaCUP12 741db8fa answered with the same mixed shape.
  const sniperAgentId = '842c28de-6b6c-445a-8c3f-cf5492422ef6'
  const v13Board = {
    ...leaderboard,
    current_bench_version: 13,
    active_bench_version: 13,
    desired_bench_version: 13,
  }
  const sniperV12 = [
    scoreRow({ validator_hotkey: '5ValA', composite: 0.794293, bench_version: 12, seed: '7211616870656561578', run_id: 'run-a12', signature: 'a1'.repeat(64), transcript_sha256: '12'.repeat(32), generated_at: '2026-10-01T00:00:00Z' }),
    scoreRow({ validator_hotkey: '5ValB', composite: 0.783237, bench_version: 12, seed: '7211616870656561578', run_id: 'run-b12', signature: 'b1'.repeat(64), transcript_sha256: '13'.repeat(32), generated_at: '2026-10-01T01:00:00Z' }),
    scoreRow({ validator_hotkey: '5ValC', composite: 0.783373, bench_version: 12, seed: '7211616870656561578', run_id: 'run-c12', signature: 'c1'.repeat(64), transcript_sha256: '14'.repeat(32), generated_at: '2026-10-01T02:00:00Z' }),
  ]
  const sniperV13 = [
    scoreRow({ validator_hotkey: '5ValD', composite: 0.133823, bench_version: 13, seed: '8811366100733494301', run_id: 'run-d13', signature: 'd1'.repeat(64), transcript_sha256: '21'.repeat(32), generated_at: '2026-10-20T00:00:00Z', gate_evidence: gateEvidence() }),
    scoreRow({ validator_hotkey: '5ValE', composite: 0.036255, bench_version: 13, seed: '8811366100733494301', run_id: 'run-e13', signature: 'e1'.repeat(64), transcript_sha256: '22'.repeat(32), generated_at: '2026-10-20T01:00:00Z', gate_evidence: gateEvidence({ posture: 'enforce' }) }),
    scoreRow({ validator_hotkey: '5ValF', composite: 0.30668, bench_version: 13, seed: '8811366100733494301', run_id: 'run-f13', signature: 'f1'.repeat(64), transcript_sha256: '23'.repeat(32), generated_at: '2026-10-20T02:00:00Z', gate_evidence: null }),
  ]
  // What production Platform served before SN-348: no version for its
  // aggregate, and an aggregate pooled across both versions.
  const sniperPooled = {
    ...agentScores,
    agent_id: sniperAgentId,
    score_count: 6,
    median_composite: 0.5449585,
    scores: [...sniperV12, ...sniperV13],
  }

  it('keeps a mixed v12/v13 record apart and reports the active v13 median', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(v13Board))
      .mockResolvedValueOnce(Response.json(sniperPooled))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: sniperAgentId })

    expect(detail).toMatchObject({
      selected_bench_version: 13,
      selected_bench_version_source: 'active',
      active_bench_version: 13,
      score_count: 3,
      total_score_count: 6,
      selected_quorum_reached: true,
      median_composite: 0.133823,
      // The pooled 0.5449585 is never reused: it belongs to no benchmark.
      median_composite_authority: 'per_benchmark_statistic',
    })
    expect(detail.scores.map((score) => score.bench_version)).toEqual([13, 13, 13])
    expect(detail.scores.map((score) => score.run_id)).toEqual(['run-d13', 'run-e13', 'run-f13'])
    // Every historical row preserved whole in its own group.
    expect(detail.other_bench_versions).toEqual([
      expect.objectContaining({
        bench_version: 12,
        score_count: 3,
        quorum_reached: true,
        median_composite: 0.783373,
        median_composite_authority: 'per_benchmark_statistic',
      }),
    ])
    const v12 = detail.other_bench_versions[0]!.scores
    expect(v12.map((score) => score.seed)).toEqual(Array(3).fill('7211616870656561578'))
    expect(v12.map((score) => score.signature)).toEqual(['a1', 'b1', 'c1'].map((hex) => hex.repeat(64)))
    expect(v12.map((score) => score.transcript_sha256)).toEqual(['12', '13', '14'].map((hex) => hex.repeat(32)))
    // The v13 rows keep their exact seeds, signatures, gates and transcripts.
    expect(detail.scores.map((score) => score.seed)).toEqual(Array(3).fill('8811366100733494301'))
    expect(detail.scores.map((score) => score.signature)).toEqual(['d1', 'e1', 'f1'].map((hex) => hex.repeat(64)))
    expect(detail.scores.map((score) => score.gate_evidence?.posture ?? null)).toEqual([
      'shadow',
      'enforce',
      null,
    ])
    expect(detail.scores[2]?.transcript_sha256).toBe('23'.repeat(32))
    expect(detail).not.toHaveProperty('bench_version')
  })

  it('selects a requested historical bench version and keeps the active one apart', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(v13Board))
      .mockResolvedValueOnce(Response.json(sniperPooled))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: sniperAgentId, benchVersion: 12 })

    expect(detail).toMatchObject({
      selected_bench_version: 12,
      selected_bench_version_source: 'requested',
      active_bench_version: 13,
      score_count: 3,
      total_score_count: 6,
      median_composite: 0.783373,
      median_composite_authority: 'per_benchmark_statistic',
    })
    expect(detail.other_bench_versions.map((group) => group.bench_version)).toEqual([13])
    expect(detail.other_bench_versions[0]?.median_composite).toBe(0.133823)
  })

  it('uses Platform\'s own per-version median only for the version Platform names', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(v13Board))
      .mockResolvedValueOnce(
        Response.json({
          ...sniperPooled,
          bench_version: 13,
          score_count: 3,
          total_score_count: 6,
          median_composite: 0.133823,
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: sniperAgentId })

    expect(detail).toMatchObject({
      score_count: 3,
      total_score_count: 6,
      median_composite: 0.133823,
      median_composite_authority: 'platform_ledger',
    })
    // Platform asserted nothing about v12, so its median stays a statistic.
    expect(detail.other_bench_versions[0]).toMatchObject({
      bench_version: 12,
      median_composite: 0.783373,
      median_composite_authority: 'per_benchmark_statistic',
    })
  })

  it('averages the two middle composites for an even per-version count', async () => {
    const fourth = scoreRow({ validator_hotkey: '5ValG', composite: 0.2, bench_version: 13, seed: '8811366100733494301', run_id: 'run-g13' })
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(v13Board))
      .mockResolvedValueOnce(
        Response.json({ ...sniperPooled, scores: [...sniperPooled.scores, fourth] }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: sniperAgentId })

    // v13 composites 0.036255, 0.133823, 0.2, 0.30668: (0.133823 + 0.2) / 2.
    expect(detail.score_count).toBe(4)
    expect(detail.total_score_count).toBe(7)
    expect(detail.median_composite).toBeCloseTo(0.1669115, 12)
    expect(detail.median_composite_authority).toBe('per_benchmark_statistic')
  })

  it('reports no aggregate for a selected version below quorum', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(v13Board))
      .mockResolvedValueOnce(
        Response.json({
          ...sniperPooled,
          // An SN-348 Platform keeps its aggregate on the finalized v12 era
          // while v13 is still short of quorum.
          bench_version: 12,
          score_count: 3,
          total_score_count: 5,
          median_composite: 0.783373,
          scores: [...sniperV12, ...sniperV13.slice(0, 2)],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: sniperAgentId })

    expect(detail).toMatchObject({
      finalized: true,
      selected_bench_version: 13,
      score_count: 2,
      total_score_count: 5,
      selected_quorum_reached: false,
      // Two scores are not a v13 median, and v12's is not v13's either.
      median_composite: null,
      median_composite_authority: null,
    })
    expect(detail.scores).toHaveLength(2)
    expect(detail.other_bench_versions[0]).toMatchObject({
      bench_version: 12,
      quorum_reached: true,
      median_composite: 0.783373,
      median_composite_authority: 'platform_ledger',
    })
  })

  it('counts every version in score history even when Platform scopes its own count', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({ ...sniperPooled, bench_version: 13, score_count: 3, total_score_count: 6, median_composite: 0.133823 }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const history = await fetchAgentScoreHistory({ agentId: sniperAgentId })

    expect(history.total_score_count).toBe(6)
    expect(history.versions.map((version) => [version.bench_version, version.median_composite])).toEqual([
      [12, 0.783373],
      [13, 0.133823],
    ])
  })

  it('names the provisional state instead of 404ing a score-history read', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(notFound('no public scores for this agent'))
      .mockResolvedValueOnce(Response.json(pipeline))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      fetchAgentScoreHistory({ agentId: provisionalAgentId }),
    ).rejects.toThrow(/'evaluating' with 1 of 3 accepted scores on bench version 7/)
  })

  it('rejects an unknown miner hotkey with an actionable error', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json(leaderboard))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchAgentScores({ minerHotkey: '5Stranger' })).rejects.toThrow(
      /No leaderboard submission found/,
    )
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('requires exactly one of agentId and minerHotkey', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchAgentScores({})).rejects.toThrow(/exactly one/i)
    await expect(
      fetchAgentScores({ agentId: topAgentId, minerHotkey: '5TopMiner' }),
    ).rejects.toThrow(/exactly one/i)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('groups accepted scores per bench version with version-over-version deltas', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json(agentScores))
    vi.stubGlobal('fetch', fetchMock)

    const history = await fetchAgentScoreHistory({ agentId: topAgentId })

    // An exact agent id needs no leaderboard resolution round-trip.
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/public/agent/${topAgentId}/scores`,
      expect.objectContaining({ method: 'GET' }),
    )
    expect(history.total_score_count).toBe(6)
    expect(history.versions).toHaveLength(2)
    expect(history.versions[0]).toMatchObject({
      bench_version: 6,
      score_count: 3,
      median_composite: 0.91,
      min_composite: 0.9,
      max_composite: 0.92,
      seeds: ['111'],
      composite_delta_vs_previous: null,
    })
    expect(history.versions[1]).toMatchObject({
      bench_version: 7,
      score_count: 3,
      median_composite: 0.957,
      seeds: ['424242'],
    })
    expect(history.versions[1]?.composite_delta_vs_previous).toBeCloseTo(0.047, 10)
    expect(history.versions[1]?.validators).toEqual(['5ValA', '5ValB', '5ValC'])
  })

  it('carries the bench v13 gate verdict through get_agent_scores and folds it into history', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(Response.json(gatedAgentScores))
      .mockResolvedValueOnce(Response.json(gatedAgentScores))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: topAgentId })
    // Active v7 is selected; the v13 rows stay whole in their own group.
    const gated =
      detail.other_bench_versions.find((group) => group.bench_version === 13)?.scores ?? []
    expect(gated).toHaveLength(3)
    expect(gated[0]?.gate_evidence).toMatchObject({
      posture: 'shadow',
      flagged_case_share: 0.75,
      catalog_gate: { catalog_suppression_rate: 0.5, posture: 'shadow' },
      twin_post_pass: { posture: 'observe', rule: 'concordant_zero' },
      gate_counts: { answer_in_prompt: 1, restraint_without_offer: 2 },
    })
    expect(gated[2]?.gate_evidence).toBeNull()
    // Pre-v13 rows never carry one.
    expect(detail.scores.find((score) => score.bench_version === 7)?.gate_evidence).toBeUndefined()
    // Aggregates only: the per-case notes never cross the Backroom boundary.
    expect(JSON.stringify(detail)).not.toContain('note_id')

    const history = await fetchAgentScoreHistory({ agentId: topAgentId })
    const v13 = history.versions.find((version) => version.bench_version === 13)
    expect(v13).toMatchObject({ score_count: 3, gate_posture: 'shadow' })
    expect(v13?.median_flagged_case_share).toBeCloseTo(0.5, 10)
    expect(history.versions.find((version) => version.bench_version === 7)).toMatchObject({
      gate_posture: null,
      median_flagged_case_share: null,
    })
  })

  it('carries the bench v16 priced inference cost and folds its medians into history', async () => {
    const pricedCost = (normalizedUsd: number, factorBps: number) => ({
      contract_id: 'priced-cost-v1',
      posture: 'enforce',
      applied: true,
      result: 'priced',
      window: 'whole_run',
      source: 'relay',
      cases: 350,
      prompt_tokens: 22_318_268,
      completion_tokens: 1_690_233,
      embedding_tokens: 294_000,
      cost_nano_usd: Math.round(normalizedUsd * 1e9),
      normalization_cases: 350,
      normalized_cost_nano_usd: Math.round(normalizedUsd * 1e9),
      reference_nano_usd: 1_000_000_000,
      ratio_bps: Math.floor(normalizedUsd * 10_000),
      floor_bps: 6000,
      factor_bps: factorBps,
      applied_factor_bps: factorBps,
      cost_usd: normalizedUsd,
      normalized_cost_usd: normalizedUsd,
      rule_consistent: true,
    })
    const v16Scores = {
      ...agentScores,
      score_count: 9,
      scores: [
        ...agentScores.scores,
        scoreRow({ validator_hotkey: '5ValA', composite: 0.61, bench_version: 16, seed: 999, run_id: 'run-a16', generated_at: '2026-11-13T00:00:00Z', gate_evidence: gateEvidence({ posture: 'enforce', priced_cost: pricedCost(1.81699, 6733) }) }),
        scoreRow({ validator_hotkey: '5ValB', composite: 0.62, bench_version: 16, seed: 999, run_id: 'run-b16', generated_at: '2026-11-13T01:00:00Z', gate_evidence: gateEvidence({ posture: 'enforce', priced_cost: pricedCost(1.70001, 7200) }) }),
        // A row that could not price its run carries no cost into the medians.
        scoreRow({ validator_hotkey: '5ValC', composite: 0.9, bench_version: 16, seed: 999, run_id: 'run-c16', generated_at: '2026-11-13T02:00:00Z', gate_evidence: gateEvidence({ posture: 'enforce', priced_cost: { ...pricedCost(0, 10_000), result: 'insufficient_evidence' } }) }),
      ],
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(v16Scores)))

    const history = await fetchAgentScoreHistory({ agentId: topAgentId })
    const v16 = history.versions.find((version) => version.bench_version === 16)
    expect(v16?.median_priced_cost_usd).toBeCloseTo((1.81699 + 1.70001) / 2, 10)
    expect(v16?.median_priced_cost_factor_bps).toBe((6733 + 7200) / 2)
    expect(history.versions.find((version) => version.bench_version === 7)).toMatchObject({
      median_priced_cost_usd: null,
      median_priced_cost_factor_bps: null,
    })
  })

  it('carries the bench v16 dueling breakdown through get_agent_scores without owner keys', async () => {
    const column = (id: string, extra: Record<string, unknown> = {}) => ({
      column_id: id, grading_bench_version: 16, n: 35, sum: 28, mean: 0.8,
      substituted: false, public_default: false, self_masked: false, contribution: 0.08,
      ...extra,
    })
    const breakdown = {
      formula: 'gate x ((1 - w x |U|) x datagen + w x sum col)',
      season_id: '8f2b6a52-3b7f-4a55-9d0c-0d6c7d2a9e11',
      season_index: 3,
      datagen_raw: 0.9,
      datagen_gate: 0.79832,
      column_weight: 0.1,
      counted_columns: 4,
      datagen_share: 0.6,
      generator_sum: 0.23,
      pre_gate_composite: 0.77,
      composite: 0.6147064,
      composite_stderr: 0.0125,
      priced_cost_applied_factor_bps: 9392,
      priced_cost_factor_bps: 9392,
      priced_cost_factor: 0.9392,
      priced_cost_posture: 'enforce',
      priced_cost_result: 'priced',
      priced_cost_window: 'whole_run',
      other_gate_factor: 0.85,
      columns: [
        column('c0', { public_default: true }),
        // A field Platform never sends is stripped, never forwarded.
        column('c1', { self_masked: true, contribution: 0, owner_key: '5SecretOwner' }),
        column('c2'),
        column('c3', { substituted: true }),
        column('c4'),
      ],
    }
    const v16Scores = {
      ...agentScores,
      score_count: 4,
      scores: [
        ...agentScores.scores,
        scoreRow({ validator_hotkey: '5ValA', composite: 0.614706, bench_version: 16, seed: 999, run_id: 'run-a16', generated_at: '2026-11-13T00:00:00Z', dueling_breakdown: breakdown }),
      ],
    }
    vi.stubGlobal(
      'fetch',
      vi.fn()
        .mockResolvedValueOnce(Response.json(leaderboard))
        .mockResolvedValueOnce(Response.json(v16Scores)),
    )

    const detail = await fetchAgentScores({ agentId: topAgentId, benchVersion: 16 })
    const [row] = detail.scores
    expect(row?.dueling_breakdown).toMatchObject({
      priced_cost_applied_factor_bps: 9392,
      priced_cost_window: 'whole_run',
      counted_columns: 4,
    })
    expect(row?.dueling_breakdown?.columns.map((c) => c.self_masked)).toEqual([
      false, true, false, false, false,
    ])
    expect(JSON.stringify(detail)).not.toContain('5SecretOwner')
    expect(JSON.stringify(detail)).not.toContain('owner_key')
    // Pre-v16 rows carry no breakdown at all.
    const v7 = detail.other_bench_versions.find((group) => group.bench_version === 7)
    expect(v7?.scores.every((score) => score.dueling_breakdown === undefined)).toBe(true)
  })

  it('reports a mixed bench v13 gate posture as null instead of picking one', async () => {
    const mixed = {
      ...gatedAgentScores,
      scores: gatedAgentScores.scores.map((score) =>
        score.run_id === 'run-b13'
          ? { ...score, gate_evidence: gateEvidence({ posture: 'enforce', flagged_case_share: 0.25 }) }
          : score,
      ),
    }
    const fetchMock = vi.fn().mockResolvedValue(Response.json(mixed))
    vi.stubGlobal('fetch', fetchMock)

    const history = await fetchAgentScoreHistory({ agentId: topAgentId })
    expect(history.versions.find((version) => version.bench_version === 13)).toMatchObject({
      gate_posture: null,
      median_flagged_case_share: 0.5,
    })
  })

  // Regression: production agent 454a09ad (lihai) on 2026-07-25. Every seed
  // below is a verbatim copy from
  // GET /api/v1/public/agent/454a09ad-.../scores and every one of them exceeds
  // Number.MAX_SAFE_INTEGER, so get_agent_scores and get_score_history failed
  // outright with `too_big` for this agent and for every other agent whose
  // seeds were derived on chain. The body has to be raw text: writing these
  // digits as JavaScript number literals in a fixture would round them before
  // the code under test ever ran, which is exactly the bug.
  const PROD_DATASET_SEED = '989366151180340909'
  const PROD_SCORE_SEEDS = [
    '6211616870656561578',
    '8713514997902241464',
    '8811366100733494301',
  ]

  function productionScoresBody() {
    const rows = PROD_SCORE_SEEDS.map((seed, index) =>
      JSON.stringify(
        scoreRow({
          validator_hotkey: `5Val${index}`,
          bench_version: 7,
          seed: 0,
          run_id: `run-${index}`,
          generated_at: `2026-07-25T0${index}:00:00Z`,
        }),
      ).replace('"seed":0', `"seed":${seed}`),
    )
    return JSON.stringify({
      ...agentScores,
      dataset_seed: 0,
      scores: [],
    })
      .replace('"dataset_seed":0', `"dataset_seed":${PROD_DATASET_SEED}`)
      .replace('"scores":[]', `"scores":[${rows.join(',')}]`)
  }

  function rawJsonResponse(body: string) {
    return new Response(body, {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }

  it('preserves 64-bit production seeds exactly through get_agent_scores', async () => {
    const body = productionScoresBody()
    // Guard the fixture itself: it must carry the real digits on the wire.
    expect(body).toContain(`"dataset_seed":${PROD_DATASET_SEED}`)
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(leaderboard))
      .mockResolvedValueOnce(rawJsonResponse(body))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchAgentScores({ agentId: topAgentId })

    expect(detail.dataset_seed).toBe(PROD_DATASET_SEED)
    expect(detail.scores.map((score) => score.seed)).toEqual(PROD_SCORE_SEEDS)
    // The whole point: the seed survives serialization into an MCP result.
    const serialized = JSON.parse(JSON.stringify(detail)) as typeof detail
    expect(serialized.dataset_seed).toBe(PROD_DATASET_SEED)
    expect(serialized.scores.map((score) => score.seed)).toEqual(PROD_SCORE_SEEDS)
    // A plain JSON.parse of the same body would have silently rounded them.
    const rounded = (JSON.parse(body) as { dataset_seed: number }).dataset_seed
    expect(String(rounded)).not.toBe(PROD_DATASET_SEED)
  })

  it('preserves 64-bit production seeds exactly through get_score_history', async () => {
    const fetchMock = vi.fn().mockResolvedValue(rawJsonResponse(productionScoresBody()))
    vi.stubGlobal('fetch', fetchMock)

    const history = await fetchAgentScoreHistory({ agentId: topAgentId })

    expect(history.versions).toHaveLength(1)
    expect(history.versions[0]?.seeds).toEqual(PROD_SCORE_SEEDS)
    expect(JSON.parse(JSON.stringify(history.versions[0]?.seeds))).toEqual(PROD_SCORE_SEEDS)
  })
})

describe('validator slot administration', () => {
  const settings = {
    max_concurrent_slots: 2,
    disk_percent_ceiling: 90,
    memory_percent_ceiling: 90,
    cpu_percent_ceiling: 0,
    resource_block_percent_ceiling: 95,
    paused_validator_hotkeys: [],
  }
  // The exact payload production answers today, before any operator revision.
  const control = {
    current: [],
    history: [],
    default: settings,
    effective: {
      revision: 0,
      scope: '*',
      settings,
      checksum: '',
      source: 'default',
      hard_slot_ceiling: 8,
      disk_restricted_slots: 1,
      max_age_seconds: 5.0,
    },
  }

  it('reads and appends the exact platform-owned slot contract', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const nextSettings = {
      max_concurrent_slots: 3,
      disk_percent_ceiling: 85,
      memory_percent_ceiling: 90,
      cpu_percent_ceiling: 0,
      resource_block_percent_ceiling: 95,
      paused_validator_hotkeys: [],
    }
    const applied = {
      ...control,
      effective: {
        ...control.effective,
        revision: 1,
        settings: nextSettings,
        checksum: 'ab'.repeat(32),
        source: 'revision',
      },
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(Response.json(applied))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchValidatorSlotSettings()).resolves.toEqual(control)
    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: nextSettings,
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          confirmation: 'APPLY VALIDATOR SLOT CAP 3',
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(applied)

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/validator-slot-settings',
      expect.objectContaining({
        method: 'POST',
        // The audited actor is always the signed-in operator, never a tool
        // argument, and the confirmation is passed through exactly as typed.
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: nextSettings,
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          actor: 'operator@omniaura.ai',
          confirmation: 'APPLY VALIDATOR SLOT CAP 3',
        }),
      }),
    )
  })

  it('names the recovery for a stale expected revision', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(
      Response.json(
        {
          detail:
            'validator slot settings changed; refresh before applying (expected 0, current 2)',
        },
        { status: 409 },
      ),
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: {
            ...settings,
            max_concurrent_slots: 3,
          },
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          confirmation: 'APPLY VALIDATOR SLOT CAP 3',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/expected 0, current 2.*get_validator_slot_settings/s)
    // Nothing is re-read after a refusal, so the operator cannot mistake a
    // fresh GET for a successful apply.
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('surfaces a platform confirmation refusal verbatim', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const detail = 'confirmation must be exactly APPLY VALIDATOR SLOT CAP 3'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(Response.json({ detail }, { status: 409 })),
    )

    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: {
            ...settings,
            max_concurrent_slots: 3,
          },
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          confirmation: 'APPLY VALIDATOR SLOT CAP 3',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/APPLY VALIDATOR SLOT CAP 3.*naming the cap|must name the cap/s)
  })

  // The empty-default failure class. The platform 422s a partial body, but a
  // client that defaults its knobs would pre-fill the omission into a full body
  // and ship a default the operator never chose.
  it('rejects a partial policy before any admin call rather than defaulting it', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: { max_concurrent_slots: 3 },
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          confirmation: 'APPLY VALIDATOR SLOT CAP 3',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects a cap the protocol ceiling cannot support before any admin call', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: {
            ...settings,
            max_concurrent_slots: 12,
          },
          reason: 'raise the cap past the advertised protocol ceiling',
          confirmation: 'APPLY VALIDATOR SLOT CAP 12',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  // The number is stated twice on purpose. A caller who types 2 into the
  // confirmation while ramping to 3 no longer agrees with themselves, and the
  // mismatch is caught before the admin API is ever reached.
  it('refuses a confirmation that names a different cap than the one being applied', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorSlotSettings(
        {
          expectedRevision: 0,
          settings: {
            ...settings,
            max_concurrent_slots: 3,
          },
          reason: 'ramp the fleet to three slots now that dispatch is stable',
          confirmation: 'APPLY VALIDATOR SLOT CAP 2',
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('pauses exactly one validator while preserving every other policy field', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const hotkey = `5${'A'.repeat(47)}`
    const pausedSettings = { ...settings, paused_validator_hotkeys: [hotkey] }
    const pausedControl = {
      ...control,
      effective: {
        ...control.effective,
        revision: 1,
        settings: pausedSettings,
        checksum: 'ab'.repeat(32),
        source: 'revision',
      },
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(control))
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(Response.json(pausedControl))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorIssuancePause(
        {
          validatorHotkey: hotkey,
          paused: true,
          expectedRevision: 0,
          reason: 'drain this validator after repeated benchmark stalls',
          confirmation: `PAUSE VALIDATOR ${hotkey}`,
        },
        'operator@omniaura.ai',
      ),
    ).resolves.toEqual(pausedControl)

    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/validator-slot-settings',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          scope: '*',
          expected_revision: 0,
          settings: pausedSettings,
          reason: 'drain this validator after repeated benchmark stalls',
          actor: 'operator@omniaura.ai',
          confirmation: `PAUSE VALIDATOR ${hotkey}`,
        }),
      }),
    )
  })

  it('refuses a stale pause before any write and preserves the newer authority', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const hotkey = `5${'A'.repeat(47)}`
    const current = {
      ...control,
      effective: { ...control.effective, revision: 2 },
    }
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(current))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setValidatorIssuancePause(
        {
          validatorHotkey: hotkey,
          paused: true,
          expectedRevision: 1,
          reason: 'drain this validator after repeated benchmark stalls',
          confirmation: `PAUSE VALIDATOR ${hotkey}`,
        },
        'operator@omniaura.ai',
      ),
    ).rejects.toThrow(/expected 1, current 2/)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})

describe('scoring lease administration (#1156)', () => {
  const input = {
    expectedRevision: 0,
    settings: { scoring_ticket_ttl_minutes: 150 },
    reason: 'v11 completions fit well inside 150 minutes',
    confirmation: 'APPLY SCORING TICKET TTL 150 MINUTES',
  }

  const refusal = async (status: number, detail: string) => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ detail }, { status }))
    vi.stubGlobal('fetch', fetchMock)
    const error = await setScoringLeaseSettings(input, 'operator@omniaura.ai').catch(
      (cause: unknown) => cause as Error,
    )
    // No re-read after a refusal, so a fresh GET is never mistaken for an apply.
    expect(fetchMock).toHaveBeenCalledTimes(1)
    return (error as Error).message
  }

  it('reserves the re-read advice for a stale or concurrent revision', async () => {
    const detail =
      'scoring lease settings changed; refresh before applying (expected 0, current 2)'
    const message = await refusal(409, detail)
    expect(message).toContain(detail)
    expect(message).toContain('re-read get_scoring_lease_settings')
  })

  it('gives a confirmation refusal confirmation-specific recovery', async () => {
    const detail = 'confirmation must be exactly APPLY SCORING TICKET TTL 150 MINUTES'
    const message = await refusal(409, detail)
    expect(message).toContain(detail)
    expect(message).toMatch(/confirmation must name the TTL this revision applies/)
    expect(message).not.toContain('re-read get_scoring_lease_settings')
  })

  it('gives an input validation refusal input-specific recovery', async () => {
    for (const detail of [
      'reason must be at least 8 characters after trimming whitespace',
      'request validation failed',
    ]) {
      const message = await refusal(422, detail)
      expect(message).toContain(detail)
      expect(message).toMatch(/revision did not change/)
      expect(message).not.toContain('re-read get_scoring_lease_settings')
    }
  })

  it('refuses whitespace-only audit input before any admin call', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    for (const overrides of [
      { reason: '            ' },
      { reason: '   short   ' },
      { confirmation: '   ' },
    ]) {
      await expect(
        setScoringLeaseSettings({ ...input, ...overrides }, 'operator@omniaura.ai'),
      ).rejects.toThrow()
    }
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('sends a trimmed reason', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ revision: 1 }))
      .mockResolvedValueOnce(
        Response.json({
          current: [],
          history: [],
          default: { scoring_ticket_ttl_minutes: 180 },
          effective: {
            revision: 1,
            scope: '*',
            settings: { scoring_ticket_ttl_minutes: 150 },
            checksum: 'cd'.repeat(32),
            source: 'revision',
            min_scoring_ticket_ttl_minutes: 60,
            max_scoring_ticket_ttl_minutes: 240,
            max_age_seconds: 5,
          },
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    await setScoringLeaseSettings(
      { ...input, reason: `   ${input.reason}   ` },
      'operator@omniaura.ai',
    )
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(JSON.parse(String(init.body)).reason).toBe(input.reason)
  })
})

describe('owner-link attestations', () => {
  const queried = '5QueriedHotkey'
  const counterparty = '5AlphaLinkedHotkey'

  const link = {
    attestation_id: '77777777-7777-4777-8777-777777777777',
    netuid: 118,
    // Sorted pair, not old/new: the link carries no direction.
    hotkey_lo: counterparty,
    hotkey_hi: queried,
    counterparty,
    evidence_grade: 'hotkey-hotkey',
    lo_key_kind: 'hotkey',
    lo_signer: counterparty,
    hi_key_kind: 'hotkey',
    hi_signer: queried,
    nonce: '88888888-8888-4888-8888-888888888888',
    issued_at: '2026-07-01T00:00:00Z',
    created_at: '2026-07-01T00:05:00Z',
    revoked_at: null,
    revoked_by: null,
    revoked_reason: null,
    active: true,
  }

  const response = {
    hotkey: queried,
    netuid: 118,
    attestations: [link],
    linked_hotkeys: [
      {
        hotkey: counterparty,
        attestation_id: link.attestation_id,
        evidence_grade: 'hotkey-hotkey',
      },
    ],
    linkage_basis: 'signed_owner_attestation',
    scope_caveat:
      'Exempts near-duplicate plagiarism screening between the linked hotkeys only; not an input to emission-slot allocation.',
  }

  it('reads the signed links for one hotkey from the admin endpoint', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(response))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchOwnerAttestations({ hotkey: queried })).resolves.toEqual(response)
    expect(fetchMock).toHaveBeenCalledWith(
      `https://platform-api.heyditto.ai/api/v1/admin/owner-attestations/${queried}`,
      expect.objectContaining({ method: 'GET' }),
    )
  })

  // All three grades are the same link as far as the exemption goes, so all
  // three have to survive the read intact: a parse that quietly dropped or
  // narrowed one would invite a reviewer to invent a strength threshold the
  // platform does not apply.
  it('round-trips every evidence grade without ranking them', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const grades = ['coldkey-coldkey', 'mixed', 'hotkey-hotkey'] as const
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          ...response,
          attestations: grades.map((grade, index) => ({
            ...link,
            attestation_id: `1111111${index}-1111-4111-8111-111111111111`,
            hotkey_lo: `5Linked${grade}`,
            counterparty: `5Linked${grade}`,
            evidence_grade: grade,
            lo_key_kind: grade === 'coldkey-coldkey' ? 'coldkey' : 'hotkey',
            hi_key_kind: grade === 'hotkey-hotkey' ? 'hotkey' : 'coldkey',
          })),
          linked_hotkeys: grades.map((grade, index) => ({
            hotkey: `5Linked${grade}`,
            attestation_id: `1111111${index}-1111-4111-8111-111111111111`,
            evidence_grade: grade,
          })),
        }),
      ),
    )

    const detail = await fetchOwnerAttestations({ hotkey: queried })

    expect(detail.attestations?.map((row) => row.evidence_grade)).toEqual([
      'coldkey-coldkey',
      'mixed',
      'hotkey-hotkey',
    ])
    expect(detail.attestations?.map((row) => row.counterparty)).toEqual([
      '5Linkedcoldkey-coldkey',
      '5Linkedmixed',
      '5Linkedhotkey-hotkey',
    ])
    expect(detail.linked_hotkeys?.map((row) => row.evidence_grade)).toEqual([
      'coldkey-coldkey',
      'mixed',
      'hotkey-hotkey',
    ])
    // Every grade is an active link; none of them is downgraded on the way in.
    expect(detail.attestations?.every((row) => row.active === true)).toBe(true)
  })

  // What a dispute turns on is whether the link was live when the submission
  // under review was made, so a revoked link must survive the read and arrive
  // marked, rather than being filtered into a cleaner-looking answer.
  it('returns a revoked link and keeps its revocation record', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        ...response,
        // Revoked links drop out of linked_hotkeys, which is why the
        // attestation list is the one a dispute has to be read against.
        linked_hotkeys: [],
        attestations: [
          {
            ...link,
            revoked_at: '2026-07-20T00:00:00Z',
            revoked_by: 'peyton@omniaura.ai',
            revoked_reason: 'Miner reported the linked hotkey compromised',
            active: false,
          },
        ],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchOwnerAttestations({ hotkey: queried })

    expect(detail.attestations).toHaveLength(1)
    expect(detail.attestations?.[0]).toMatchObject({
      counterparty,
      hotkey_lo: counterparty,
      hotkey_hi: queried,
      revoked_at: '2026-07-20T00:00:00Z',
      revoked_by: 'peyton@omniaura.ai',
      active: false,
    })
    expect(detail.linked_hotkeys).toEqual([])
  })

  // Having no signed link is the ordinary case, not a failure — and it is the
  // answer that matters most when a miner claims otherwise.
  it('reads an unknown hotkey as empty lists rather than an error', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          hotkey: '5NeverLinked',
          netuid: 118,
          attestations: [],
          linked_hotkeys: [],
          linkage_basis: 'signed_owner_attestation',
          scope_caveat: 'No signed owner link is recorded for this hotkey.',
        }),
      ),
    )

    const detail = await fetchOwnerAttestations({ hotkey: '5NeverLinked' })

    expect(detail.attestations).toEqual([])
    expect(detail.linked_hotkeys).toEqual([])
  })

  // A platform that predates a field parses as unknown instead of failing and
  // taking the whole review surface down with it. Identity stays strict: a
  // link we cannot name both ends of is not a link a reviewer can act on.
  it('parses a platform that predates the grade, revocation, and scope fields', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          hotkey: queried,
          attestations: [
            {
              attestation_id: link.attestation_id,
              hotkey_lo: counterparty,
              hotkey_hi: queried,
              counterparty,
            },
          ],
        }),
      ),
    )

    const detail = await fetchOwnerAttestations({ hotkey: queried })

    expect(detail.attestations?.[0]).toMatchObject({
      counterparty,
      // Unknown, not "ungraded-and-therefore-weaker".
      evidence_grade: null,
      lo_key_kind: null,
      hi_key_kind: null,
      revoked_at: null,
      // Unknown, not "live": revoked_at stays the field a dispute reads.
      active: null,
      netuid: null,
    })
    expect(detail.linked_hotkeys).toEqual([])
    expect(detail.scope_caveat).toBeNull()
  })

  it('refuses a link whose counterparty the platform did not name', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          hotkey: queried,
          attestations: [{ ...link, counterparty: undefined }],
        }),
      ),
    )

    await expect(fetchOwnerAttestations({ hotkey: queried })).rejects.toThrow()
  })

  it('rejects a hotkey shorter than any real key before calling the platform', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchOwnerAttestations({ hotkey: '5' })).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('validator fleet context', () => {
  // The platform already publishes advertised capacity and reported disk on its
  // heartbeat view, so the slot console reads that rather than asking for a new
  // admin endpoint.
  const fleet = {
    generated_at: '2026-07-25T21:17:06.573455Z',
    active_bench_version: 7,
    validators: [
      {
        validator_hotkey: '5CqJAjSjabcdefghijklmnopqrstuvwxyz01234567890',
        software_version: '7.0.0',
        protocol_version: 15,
        state: 'running_benchmark',
        configured_slots: 4,
        healthy_slots: ['slot-0', 'slot-1', 'slot-2', 'slot-3'],
        admission: 'accepting',
        active_benchmarks: [{ slot_id: 'slot-0' }, { slot_id: 'slot-1' }],
        assignment_state: 'synchronized',
        reported_at: '2026-07-25T21:16:00Z',
        seen_at: '2026-07-25T21:16:30Z',
        online: true,
        availability: 'available',
        health: 'healthy',
        bench_serviceability: 'serving',
        system_metrics: {
          cpu_percent: 40,
          memory_percent: 55,
          disk_percent: 85,
          docker_status: 'healthy',
          running_containers: 4,
          unhealthy_containers: 0,
        },
      },
    ],
  }

  afterEach(() => {
    vi.unstubAllGlobals()
    delete process.env.DITTO_ADMIN_API_TOKEN
  })

  it('keeps only what a cap decision needs from the heartbeat view', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(fleet))
    vi.stubGlobal('fetch', fetchMock)

    const parsed = await fetchValidatorFleet()

    expect(fetchMock).toHaveBeenCalledWith(
      'https://platform-api.heyditto.ai/api/v1/public/validators',
      expect.objectContaining({ method: 'GET' }),
    )
    // Only the fields a cap decision reads survive the parse; the rest of the
    // heartbeat view (stack identity, per-check progress, capabilities) is
    // dropped rather than shipped to the browser.
    expect(parsed?.validators[0]).toEqual({
      validator_hotkey: fleet.validators[0].validator_hotkey,
      configured_slots: 4,
      healthy_slot_count: 4,
      admission: 'accepting',
      active_benchmark_count: 2,
      online: true,
      disk_percent: 85,
      bench_serviceability: 'serving',
      orphaned_slots: [],
      updater_status: null,
    })
  })

  it('keeps software and stack identity for MCP fleet observability', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        ...fleet,
        validators: [
          {
            ...fleet.validators[0],
            stack: {
              mode: 'managed',
              compose_schema: 2,
              release_descriptor_digest: `sha256:${'c'.repeat(64)}`,
              components: {
                ditto_subnet: {
                  image_digest: `sha256:${'a'.repeat(64)}`,
                  source_revision: 'a'.repeat(40),
                  version: '0.64.0',
                  provenance: 'signed_descriptor',
                },
                dittobench_api: {
                  image_digest: `sha256:${'d'.repeat(64)}`,
                  source_revision: 'd'.repeat(40),
                  version: '0.64.0',
                  provenance: 'signed_descriptor',
                },
                sandbox_docker: {
                  image_digest: `sha256:${'e'.repeat(64)}`,
                  source_revision: 'e'.repeat(40),
                  version: '0.64.0',
                  provenance: 'signed_descriptor',
                },
                model_relay: {
                  image_digest: `sha256:${'f'.repeat(64)}`,
                  source_revision: 'f'.repeat(40),
                  version: '0.64.0',
                  provenance: 'signed_descriptor',
                },
                pylon: {
                  image_digest: `sha256:${'g'.repeat(64)}`,
                  source_revision: 'g'.repeat(40),
                  version: '0.64.0',
                  provenance: 'signed_descriptor',
                },
                ollama: null,
              },
            },
            capabilities: {
              scorer_benchmarks: {
                status: 'fresh_verified',
                software_version: '0.64.0',
                source_revision: 'd'.repeat(40),
                supported_bench_versions: [11],
              },
            },
          },
        ],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const parsed = await fetchValidatorFleetObservability()
    expect(parsed.validators[0]).toMatchObject({
      validator_hotkey: fleet.validators[0].validator_hotkey,
      software_version: '7.0.0',
      protocol_version: 15,
      scorer: {
        status: 'fresh_verified',
        source_revision: 'd'.repeat(40),
      },
      stack: {
        mode: 'managed',
        components: {
          dittobench_api: { source_revision: 'd'.repeat(40) },
          model_relay: { source_revision: 'f'.repeat(40) },
        },
      },
    })
  })

  // Advisory context must never take down the page that carries the kill switch.
  it('resolves to null when the fleet read fails', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ detail: 'nope' }, { status: 503 })),
    )

    await expect(fetchValidatorFleet()).resolves.toBeNull()
  })

  it('fails closed when MCP fleet observability cannot read heartbeats', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ detail: 'nope' }, { status: 503 })),
    )

    await expect(fetchValidatorFleetObservability()).rejects.toThrow()
  })
})

describe('owner footprint', () => {
  const alphaAgentId = '55555555-5555-4555-8555-555555555555'

  const footprint = {
    identifier: '5TopMiner',
    identifier_kind: 'miner_hotkey',
    depth: 1,
    miner_coldkeys: ['5Cold'],
    hotkey_count: 2,
    submission_count: 3,
    expansion_complete: true,
    ownership_basis: 'evaluation_payment_records',
    linkage_caveat:
      'Coldkeys here are payment-time records of who paid for each evaluation, not on-chain metagraph ownership.',
    hotkeys: [
      {
        miner_hotkey: '5TopMiner',
        miner_coldkeys: ['5Cold'],
        link_hop: 0,
        submission_count: 2,
        paid_submission_count: 2,
        latest_submitted_at: '2026-07-22T00:00:00Z',
        agents_truncated: false,
        agents: [
          {
            agent_id: alphaAgentId,
            agent_name: 'apex-agent',
            agent_version: 4,
            agent_status: 'scored',
            artifact_sha256: 'ab'.repeat(32),
            submitted_at: '2026-07-22T00:00:00Z',
            miner_coldkey: '5Cold',
          },
        ],
      },
      {
        miner_hotkey: '5Sibling',
        miner_coldkeys: ['5Cold'],
        link_hop: 1,
        submission_count: 1,
        paid_submission_count: 1,
        latest_submitted_at: '2026-07-19T00:00:00Z',
        agents_truncated: false,
        agents: [],
      },
    ],
  }

  const leaderboard = {
    generated_at: '2026-07-23T00:00:00Z',
    count: 1,
    current_bench_version: 7,
    active_bench_version: 7,
    desired_bench_version: 7,
    available_bench_versions: [7],
    selection_mode: 'authoritative',
    entries: [
      {
        rank: 1,
        finalized: true,
        score_count: 3,
        score_quorum: 3,
        agent_id: alphaAgentId,
        agent_name: 'apex-agent',
        agent_version: 4,
        miner_hotkey: '5TopMiner',
        miner_uid: 12,
        registered: true,
        emission_eligible: true,
        composite: 0.957,
        tool_mean: 0.981,
        memory_mean: 0.933,
        first_seen: '2026-07-01T00:00:00Z',
        eligible: true,
        bench_version: 7,
      },
    ],
    emissions: null,
  }

  it('joins linked hotkeys with their current leaderboard standing', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'platform-admin-token'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(footprint))
      .mockResolvedValueOnce(Response.json(leaderboard))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchOwnerFootprint({ key: '5TopMiner' })

    // Linkage comes from the admin owner ledger; standings from the admin
    // leaderboard so reserved-handle collisions keep their stored names.
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/miner-owners/5TopMiner?depth=1&agents_per_hotkey=10',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      'https://platform-api.heyditto.ai/api/v1/admin/leaderboard',
      expect.objectContaining({ method: 'GET' }),
    )
    const boardHeaders = (
      fetchMock.mock.calls[1]?.[1] as { headers: Record<string, string> }
    ).headers
    expect(boardHeaders.Authorization).toBe('Bearer platform-admin-token')

    expect(detail.hotkey_count).toBe(2)
    expect(detail.ranked_hotkey_count).toBe(1)
    expect(detail.active_bench_version).toBe(7)
    expect(detail.hotkeys[0]).toMatchObject({
      miner_hotkey: '5TopMiner',
      link_hop: 0,
      leaderboard: { rank: 1, emission_eligible: true },
    })
    // A linked hotkey with no board row is absent from the leaderboard, which
    // is not the same as ineligible.
    expect(detail.hotkeys[1]?.leaderboard).toBeNull()
    expect(detail.ownership_basis).toBe('evaluation_payment_records')
  })

  it('forwards depth and per-hotkey bounds to the platform', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'platform-admin-token'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ ...footprint, depth: 2, expansion_complete: false }),
      )
      .mockResolvedValueOnce(Response.json(leaderboard))
    vi.stubGlobal('fetch', fetchMock)

    const detail = await fetchOwnerFootprint({
      key: '5Cold',
      depth: 2,
      agentsPerHotkey: 3,
    })

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      'https://platform-api.heyditto.ai/api/v1/admin/miner-owners/5Cold?depth=2&agents_per_hotkey=3',
      expect.objectContaining({ method: 'GET' }),
    )
    expect(detail.expansion_complete).toBe(false)
  })

  it('rejects a key outside the accepted length before calling the platform', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchOwnerFootprint({ key: '5' })).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('lease revocation ledger', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    delete process.env.DITTO_ADMIN_API_TOKEN
  })

  it('sends every filter, repeating the ones the platform takes as lists', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const agentId = '90cb5697-cbc1-40f4-a27e-439a7986a054'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        generated_at: '2026-07-27T18:00:00Z',
        total: 1,
        revocations: [
          {
            audit_id: '22222222-2222-4222-8222-222222222222',
            agent_id: agentId,
            validator_hotkey: '5Validator',
            slot_id: 'slot-1',
            bench_version: 7,
            action: 'operator_evicted',
            reason: 'operator_evicted_occupied_not_progressing',
            context: 'issue_ticket',
            recorded_at: '2026-07-27T17:59:00Z',
            evidence: { lease_age_seconds: 5400, heartbeat_seen_at: null },
          },
        ],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const parsed = await fetchLeaseRevocations({
      agentId,
      validatorHotkey: '5Validator',
      action: ['operator_evicted', 'force_expired'],
      context: ['issue_ticket'],
      since: '2026-07-27T00:00:00Z',
      limit: 25,
      offset: 5,
    })

    const [url] = fetchMock.mock.calls[0] as [string, RequestInit]
    const query = new URL(url).searchParams
    expect(new URL(url).pathname).toBe('/api/v1/admin/lease-revocations')
    expect(query.get('agent_id')).toBe(agentId)
    expect(query.get('validator_hotkey')).toBe('5Validator')
    // `action` and `context` are `Annotated[list[str] | None, Query()]` on the
    // platform, so a second value has to arrive as a second parameter; joining
    // them would filter for one literal action named "a,b" and answer empty.
    expect(query.getAll('action')).toEqual(['operator_evicted', 'force_expired'])
    expect(query.getAll('context')).toEqual(['issue_ticket'])
    expect(query.get('since')).toBe('2026-07-27T00:00:00Z')
    expect(query.get('limit')).toBe('25')
    expect(query.get('offset')).toBe('5')
    // Evidence survives the round trip untouched, including a null value that a
    // "drop the empties" pass would have quietly removed.
    expect(parsed.revocations[0].evidence).toEqual({
      lease_age_seconds: 5400,
      heartbeat_seen_at: null,
    })
  })

  it('reads an empty production ledger without inventing a failure', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        generated_at: '2026-07-27T18:00:00Z',
        total: 0,
        revocations: [],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const parsed = await fetchLeaseRevocations({})

    // No filters, just the bounded defaults, which is what an operator opening
    // the ledger cold actually sends.
    const query = new URL((fetchMock.mock.calls[0] as [string, RequestInit])[0])
      .searchParams
    expect(query.get('limit')).toBe('50')
    expect(query.get('offset')).toBe('0')
    expect(query.get('agent_id')).toBeNull()
    // Empty is an answer: the platform has revoked nothing in the window, so a
    // run that died did so by some other path.
    expect(parsed).toEqual({
      generated_at: '2026-07-27T18:00:00Z',
      total: 0,
      revocations: [],
    })
  })
})


describe('verified contributors and CLA rollout', () => {
  it('rejects malformed recovery IDs before any Platform request', async () => {
    const fetchMock = vi.fn(); vi.stubGlobal('fetch', fetchMock)
    await expect(fetchGithubRevocationPreflight({ linkId: 'not-a-uuid' })).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('reads exact recovery guards and carries the operator on revocation', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(githubRevocationFixture))
      .mockResolvedValueOnce(Response.json(revokedGithubFixture))
    vi.stubGlobal('fetch', fetchMock)
    const linkId = contributorFixture.link.link_id
    expect(await fetchGithubRevocationPreflight({ linkId })).toEqual(githubRevocationFixture)
    const result = await revokeMinerGithubLink('operator@omniaura.ai', {
      linkId, reason: 'recover a verified hostile link', confirmation: githubRevocationFixture.confirmation,
      actor: 'untrusted-input@invalid.example',
    })
    expect(result).toEqual(revokedGithubFixture)
    expect(fetchMock.mock.calls[1][0]).toContain(`/admin/github-links/${linkId}/revoke`)
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
      reason: 'recover a verified hostile link', confirmation: githubRevocationFixture.confirmation,
    })
    expect(fetchMock.mock.calls[1][1].headers['X-Admin-Actor']).toBe('operator@omniaura.ai')
  })

  describe('when the GitHub link revocation outcome is not a plain success', () => {
    const linkId = contributorFixture.link.link_id
    const revokeInput = { linkId, reason: 'recover a verified hostile link', confirmation: githubRevocationFixture.confirmation }
    const envelope = (message: string, status: number) => Response.json({ error_code: 3000, message, request_id: null }, { status })

    it.each([
      ['a timeout', () => Promise.reject(new DOMException('timed out', 'TimeoutError'))],
      ['an already revoked retry', () => envelope('GitHub link is already revoked', 409)],
    ] as const)('returns its own revocation found by the read-back after %s', async (_name, failure) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockImplementationOnce(failure).mockResolvedValueOnce(Response.json(revokedGithubFixture))
      vi.stubGlobal('fetch', fetchMock)
      expect(await revokeMinerGithubLink('operator@omniaura.ai', revokeInput)).toEqual(revokedGithubFixture)
      expect(fetchMock.mock.calls[1][0]).toMatch(new RegExp(`/admin/github-links/${linkId}$`))
    })

    it('reports a possible revocation that is not visible yet', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(envelope('upstream exploded', 502))
        .mockResolvedValueOnce(Response.json(githubRevocationFixture)))
      await expect(revokeMinerGithubLink('operator@omniaura.ai', revokeInput))
        .rejects.toThrow(/revocation may have committed .*Retry revoke_miner_github_link with the same input/)
    })

    it.each([
      ['another operator', { ...revokedGithubFixture, operator_revocation: { ...revokedGithubFixture.operator_revocation, actor: 'someone-else@omniaura.ai' } }, 'already revoked by someone-else@omniaura.ai'],
      ['its miner', { ...revokedGithubFixture, operator_revocation: null }, 'already unlinked by its miner'],
    ])('fails as not applied when %s revoked it first', async (_name, control, message) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(Response.json(control)))
      await expect(revokeMinerGithubLink('operator@omniaura.ai', revokeInput)).rejects.toThrow(message)
    })

    it.each([[401], [404], [422]])('fails without a read-back after a %i', async (status) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockResolvedValueOnce(envelope('refused', status))
      vi.stubGlobal('fetch', fetchMock)
      await expect(revokeMinerGithubLink('operator@omniaura.ai', revokeInput)).rejects.toThrow('refused')
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
  })

  it('preserves signed public identity and resolves a numeric account to its hotkey consent', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json(contributorFixture))
      .mockResolvedValueOnce(Response.json(contributorFixture))
      .mockResolvedValueOnce(Response.json(claStatusFixture))
    vi.stubGlobal('fetch', fetchMock)
    expect(await fetchMinerGithubLink({ hotkey: 'fixture' })).toEqual(contributorFixture)
    expect(await fetchGithubContributor({ githubUserId: 100 })).toEqual({ ...contributorFixture, cla: claStatusFixture, cla_error: null })
    expect(fetchMock.mock.calls[1][0]).toContain('/public/github-account/100')
  })

  it('keeps the resolved GitHub identity when only the CLA read fails', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(Response.json(contributorFixture))
      .mockResolvedValueOnce(Response.json({ detail: 'upstream exploded' }, { status: 503 })))
    const result = await fetchGithubContributor({ githubUserId: 100 })
    expect(result).toMatchObject({ ...contributorFixture, cla: null })
    expect(result.cla_error).toBe('Identity resolved, but reading CLA status failed: upstream exploded')
  })

  it.each([2 ** 53, Number.MAX_VALUE])('rejects an unsafe GitHub id %s instead of looking up a rounded one', async (githubUserId) => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(fetchGithubContributor({ githubUserId })).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('pages policy history and reads adoption without synthesizing consent', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ ...claControlFixture, history_limit: 10, history_offset: 10 }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await fetchClaPolicy({ historyLimit: 10, historyOffset: 10 })).toMatchObject({ unsigned_active_hotkeys: 1, history_limit: 10, history_offset: 10 })
    expect(fetchMock.mock.calls[0][0]).toContain('history_limit=10&history_offset=10')
  })

  it('forwards revision, confirmation and the signed-in operator on policy changes', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(claShadowRevisionFixture)).mockResolvedValueOnce(Response.json(claControlFixture))
    vi.stubGlobal('fetch', fetchMock)
    expect(await updateClaPolicy('operator@omniaura.ai', { expectedRevision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' }))
      .toEqual({ applied: claShadowRevisionFixture, policy: claControlFixture, refresh_error: null })
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ expected_revision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' })
    expect(fetchMock.mock.calls[0][1].headers['X-Admin-Actor']).toBe('operator@omniaura.ai')
  })

  it('reports a committed policy change even when the follow-up read fails', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(claShadowRevisionFixture))
      .mockResolvedValueOnce(Response.json({ detail: 'upstream exploded' }, { status: 503 }))
    vi.stubGlobal('fetch', fetchMock)
    const updated = await updateClaPolicy('operator@omniaura.ai', { expectedRevision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' })
    expect(updated).toMatchObject({ applied: claShadowRevisionFixture, policy: null })
    expect(updated.refresh_error).toContain('revision 1 was committed')
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('reports nothing applied when Platform refuses the policy write as busy', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ error_code: 3000, message: 'CLA policy is busy with in-flight uploads; retry shortly', request_id: null }, { status: 503 }))
    vi.stubGlobal('fetch', fetchMock)
    await expect(updateClaPolicy('operator@omniaura.ai', { expectedRevision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' }))
      .rejects.toThrow('Nothing was applied: retry with the same expectedRevision.')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('fails without claiming a possible commit when the policy write is never sent', async () => {
    delete process.env.DITTO_ADMIN_API_TOKEN
    delete process.env.DITTO_PLATFORM_ADMIN_TOKEN
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(updateClaPolicy('operator@omniaura.ai', { expectedRevision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' }))
      .rejects.toThrow('not configured')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  describe('when the policy write outcome is not a plain success', () => {
    const input = { expectedRevision: 0, mode: 'shadow', reason: 'measure consent adoption', confirmation: 'SET CLA GATE SHADOW' }
    const envelope = (message: string, status: number) => Response.json({ error_code: 3000, message, request_id: null }, { status })
    const control = (current: object) => Response.json({ ...claControlFixture, current })
    const uncertain = [
      ['a 5xx', () => envelope('upstream exploded', 502)],
      ['a timeout', () => Promise.reject(new DOMException('timed out', 'TimeoutError'))],
      ['a lost connection', () => Promise.reject(new TypeError('socket closed after send'))],
    ] as const

    it.each(uncertain)('returns the revision the read-back finds after %s', async (_name, failure) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockImplementationOnce(failure)
        .mockResolvedValueOnce(control(claShadowRevisionFixture))
        .mockResolvedValueOnce(control(claShadowRevisionFixture))
      vi.stubGlobal('fetch', fetchMock)
      expect(await updateClaPolicy('operator@omniaura.ai', input)).toMatchObject({ applied: claShadowRevisionFixture, refresh_error: null })
      expect(fetchMock).toHaveBeenCalledTimes(3)
    })

    it.each(uncertain)('reports an unknown outcome with the observed policy after %s', async (_name, failure) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockImplementationOnce(failure).mockResolvedValueOnce(Response.json(claControlFixture))
      vi.stubGlobal('fetch', fetchMock)
      const result = await updateClaPolicy('operator@omniaura.ai', input)
      expect(result).toMatchObject({ applied: null, policy: claControlFixture })
      expect(result.refresh_error).toContain('may have committed')
      expect(result.refresh_error).toContain('not visible yet')
      expect(result.refresh_error).toContain('Retry with the same input')
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })

    it('fails as not applied when an unreadable 2xx meets a revision by another operator', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({ unexpected: true }))
        .mockResolvedValueOnce(control({ ...claShadowRevisionFixture, actor: 'someone-else@omniaura.ai' })))
      await expect(updateClaPolicy('operator@omniaura.ai', input))
        .rejects.toThrow('Revision 1 was already written by someone-else@omniaura.ai, so this write cannot have applied.')
    })

    it('finds its revision beyond the first history page', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const later = { ...claShadowRevisionFixture, revision: 31, parent_revision: 30, actor: 'someone-else@omniaura.ai' }
      const fetchMock = vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later, history: [later], history_total: 32 }))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later, history: [claShadowRevisionFixture], history_total: 32 }))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later }))
      vi.stubGlobal('fetch', fetchMock)
      expect(await updateClaPolicy('operator@omniaura.ai', input)).toMatchObject({ applied: claShadowRevisionFixture, refresh_error: null })
      expect(fetchMock.mock.calls[2][0]).toContain('history_limit=1&history_offset=30')
    })

    it('re-anchors the history page when another revision commits between reads', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const later = (revision: number) => ({ ...claShadowRevisionFixture, revision, parent_revision: revision - 1, actor: 'someone-else@omniaura.ai' })
      const fetchMock = vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later(31), history: [later(31)], history_total: 32 }))
        // Revision 32 commits before the page read, so offset 30 lands on 2.
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later(32), history: [later(2)], history_total: 33 }))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later(32), history: [claShadowRevisionFixture], history_total: 33 }))
        .mockResolvedValueOnce(Response.json({ ...claControlFixture, current: later(32) }))
      vi.stubGlobal('fetch', fetchMock)
      expect(await updateClaPolicy('operator@omniaura.ai', input)).toMatchObject({ applied: claShadowRevisionFixture, refresh_error: null })
      expect(fetchMock.mock.calls[2][0]).toContain('history_limit=1&history_offset=30')
      expect(fetchMock.mock.calls[3][0]).toContain('history_limit=1&history_offset=31')
    })

    it('reports a commit the fallback read finds after the read-back failed', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(envelope('upstream exploded', 503))
        .mockResolvedValueOnce(control(claShadowRevisionFixture))
      vi.stubGlobal('fetch', fetchMock)
      expect(await updateClaPolicy('operator@omniaura.ai', input)).toMatchObject({ applied: claShadowRevisionFixture, refresh_error: null })
      expect(fetchMock).toHaveBeenCalledTimes(3)
    })

    it('fails as not applied when the fallback read finds another operator\'s revision', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(envelope('upstream exploded', 503))
        .mockResolvedValueOnce(control({ ...claShadowRevisionFixture, actor: 'someone-else@omniaura.ai' })))
      await expect(updateClaPolicy('operator@omniaura.ai', input))
        .rejects.toThrow('Revision 1 was already written by someone-else@omniaura.ai, so this write cannot have applied.')
    })

    it('fails as not applied when another operator wrote the next revision', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(control({ ...claShadowRevisionFixture, actor: 'someone-else@omniaura.ai' })))
      await expect(updateClaPolicy('operator@omniaura.ai', input))
        .rejects.toThrow('Revision 1 was already written by someone-else@omniaura.ai, so this write cannot have applied.')
    })

    it('returns its own earlier revision when a retry meets the revision guard', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(envelope('CLA policy revision changed; refresh before applying', 409))
        .mockResolvedValueOnce(control(claShadowRevisionFixture))
        .mockResolvedValueOnce(control(claShadowRevisionFixture)))
      expect(await updateClaPolicy('operator@omniaura.ai', input)).toMatchObject({ applied: claShadowRevisionFixture, refresh_error: null })
    })

    it.each([
      ['a revision guard owned by someone else', envelope('CLA policy revision changed; refresh before applying', 409), 2],
      ['an auth failure', envelope('bad token', 401), 1],
      ['a confirmation refusal', envelope('explicit CLA gate confirmation is required', 422), 1],
    ])('does not report success after %s', async (_name, response, calls) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockResolvedValueOnce(response)
        .mockResolvedValueOnce(control({ ...claShadowRevisionFixture, actor: 'someone-else@omniaura.ai' }))
      vi.stubGlobal('fetch', fetchMock)
      await expect(updateClaPolicy('operator@omniaura.ai', input)).rejects.toThrow()
      expect(fetchMock).toHaveBeenCalledTimes(calls)
    })

    it('reports a probably committed write whose 2xx body is unreadable', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({ unexpected: true }))
        .mockResolvedValueOnce(envelope('upstream exploded', 503))
        .mockResolvedValueOnce(envelope('upstream exploded', 503)))
      const result = await updateClaPolicy('operator@omniaura.ai', input)
      expect(result).toMatchObject({ applied: null, policy: null })
      expect(result.refresh_error).toContain('probably committed')
      expect(result.refresh_error).toContain('call get_cla_policy')
    })
  })

  it('publishes only explicit immutable text metadata with operator attribution', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn().mockResolvedValue(Response.json(claVersionFixture))
    vi.stubGlobal('fetch', fetchMock)
    await publishClaVersion('operator@omniaura.ai', { version: 1, sha256: 'ab'.repeat(32), text: 'TEST FIXTURE ONLY. NOT A LEGAL AGREEMENT.', effectiveAt: '2026-10-14T00:00:00Z', reason: 'test-only publication transport', confirmation: 'PUBLISH CLA 1 ' + 'ab'.repeat(32) })
    const body = JSON.parse(fetchMock.mock.calls[0][1].body)
    expect(body).toMatchObject({ version: 1, sha256: 'ab'.repeat(32), effective_at: '2026-10-14T00:00:00Z' })
    expect(body).not.toHaveProperty('actor')
    expect(fetchMock.mock.calls[0][1].headers['X-Admin-Actor']).toBe('operator@omniaura.ai')
  })

  describe('when the publish outcome is not a plain success', () => {
    const publishInput = { version: 1, sha256: 'ab'.repeat(32), text: 'TEST FIXTURE ONLY. NOT A LEGAL AGREEMENT.', effectiveAt: '2026-10-14T00:00:00Z', reason: 'test-only publication transport', confirmation: 'PUBLISH CLA 1 ' + 'ab'.repeat(32) }
    const envelope = (message: string, status: number) => Response.json({ error_code: 3000, message, request_id: null }, { status })

    it('returns the committed version after a timeout or a duplicate retry', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(Response.json(claVersionFixture))
        .mockResolvedValueOnce(envelope('CLA versions must increase and effective dates must not move backwards', 409))
        .mockResolvedValueOnce(Response.json(claVersionFixture))
      vi.stubGlobal('fetch', fetchMock)
      await expect(publishClaVersion('operator@omniaura.ai', publishInput)).resolves.toEqual(claVersionFixture)
      await expect(publishClaVersion('operator@omniaura.ai', publishInput)).resolves.toEqual(claVersionFixture)
      expect(fetchMock.mock.calls[1][0]).toMatch(/\/api\/v1\/public\/cla\/versions\/1$/)
      expect(fetchMock).toHaveBeenCalledTimes(4)
    })

    it('reports a possible commit that is not visible yet', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(envelope('upstream exploded', 502))
        .mockResolvedValueOnce(envelope('CLA version is not published', 404)))
      await expect(publishClaVersion('operator@omniaura.ai', publishInput))
        .rejects.toThrow(/may have committed \(upstream exploded; it is not visible yet and may still commit\)\. Retry publish_cla_version with the same input/)
    })

    it('fails as not applied when the version holds different text after a timeout', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new DOMException('timed out', 'TimeoutError'))
        .mockResolvedValueOnce(Response.json({ ...claVersionFixture, sha256: 'cd'.repeat(32) })))
      await expect(publishClaVersion('operator@omniaura.ai', publishInput))
        .rejects.toThrow('CLA version 1 is already published with a different digest or effective date, so this write cannot have applied.')
    })

    it('returns the committed version when the 2xx body is unreadable', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({ unexpected: true }))
        .mockResolvedValueOnce(Response.json(claVersionFixture)))
      await expect(publishClaVersion('operator@omniaura.ai', publishInput)).resolves.toEqual(claVersionFixture)
    })

    it('explains a 409 whose read-back fails instead of reporting a plain conflict', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(envelope('CLA versions must increase and effective dates must not move backwards', 409))
        .mockResolvedValueOnce(envelope('rate limited', 429)))
      await expect(publishClaVersion('operator@omniaura.ai', publishInput))
        .rejects.toThrow('an earlier attempt may already have applied this write')
    })

    it('keeps a conflicting 409 when the version holds different text', async () => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(envelope('CLA versions must increase and effective dates must not move backwards', 409))
        .mockResolvedValueOnce(Response.json({ ...claVersionFixture, sha256: 'cd'.repeat(32) })))
      await expect(publishClaVersion('operator@omniaura.ai', publishInput)).rejects.toThrow('CLA versions must increase')
    })

    it.each([
      [envelope('CLA policy is busy with in-flight uploads; retry shortly', 503), 'Nothing was applied: retry with the same input.'],
      [envelope('CLA text does not match the supplied digest or exceeds the size limit', 400), 'does not match the supplied digest'],
    ])('fails without a read-back when nothing was applied (%#)', async (response, message) => {
      process.env.DITTO_ADMIN_API_TOKEN = 'secret'
      const fetchMock = vi.fn().mockResolvedValueOnce(response)
      vi.stubGlobal('fetch', fetchMock)
      await expect(publishClaVersion('operator@omniaura.ai', publishInput)).rejects.toThrow(message)
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
  })

  it.each(['tomorrow', '2026-10-14', '2026-10-14T00:00:00'])('rejects effectiveAt %s before publishing', async (effectiveAt) => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(publishClaVersion('operator@omniaura.ai', { version: 1, sha256: 'ab'.repeat(32), text: 'TEST FIXTURE ONLY. NOT A LEGAL AGREEMENT.', effectiveAt, reason: 'test-only publication transport', confirmation: 'PUBLISH CLA 1 ' + 'ab'.repeat(32) }))
      .rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
