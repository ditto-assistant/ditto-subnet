import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  INFRA_COST_CONFIRMATION,
  listPopiEvaluationsInputSchema,
  mintPopiReceiptInputSchema,
  retryPopiEvaluationInputSchema,
  setPopiSettingsInputSchema,
  setSn118InfraCostsInputSchema,
  updatePopiReceiptInputSchema,
  updatePopiTrackInstructionsInputSchema,
  upsertPopiCapabilityInputSchema,
} from '../lib/popi.schemas'
import {
  fetchPopiEconomics,
  fetchPopiStatus,
  fetchPopiTracks,
  fetchSn118InfraCosts,
  listPopiCapabilities,
  listPopiEvaluations,
  listPopiImpact,
  listPopiPendingCandidates,
  listPopiReceipts,
  mintPopiReceipt,
  recordPopiEvaluation,
  recordPopiImpact,
  retryPopiEvaluation,
  setPopiSettings,
  setSn118InfraCosts,
  updatePopiReceipt,
  updatePopiTrackInstructions,
  upsertPopiCapability,
} from './popi.service'

const baseSettings = {
  mode: 'off',
  hybrid_popi_share_bps: 5000,
  agent_popi_share_bps: 6400,
  generator_pobi_share_bps: 1600,
  security_popi_share_bps: 800,
  gate_slice_share_bps: 1200,
  agent_target_active_credits: 10,
  generator_target_active_credits: 4,
  security_target_active_credits: 4,
  gate_target_active_submissions: 5,
  min_burn_bps: 0,
  taper_curve: 'power_law',
  taper_tau_days: 30,
  taper_power_p: 1.5,
  taper_half_life_days: 45,
  tier_credits: { T1: 1, T2: 3, T3: 8 },
  gate_window_days: 14,
  agent_gate_quality_floor: 0.7,
  generator_gate_discrimination_floor: 0.15,
  disable_continual_retests: false,
  disable_dueling_seasons: false,
  disable_top5_confirmations: false,
  single_pass_generator_gate: false,
  agent_stage1_quorum: 3,
  security_target_repos: ['ditto-assistant/mac-runner'],
  track_instructions: {
    agent: {
      title: 'Agent PoPI',
      summary: 'Generalizable agent improvements.',
      submission_channel: 'dittobench_agent_upload',
      submission_url: 'https://dittobench.ai/reviews',
      skill_repo_url: null,
      how_to_submit: ['Upload via ditto upload'],
      focus_areas: ['Long-horizon memory'],
      instructions_markdown: '## Agent guide',
    },
    generator: {
      title: 'Generator PoBI',
      summary: 'DittoBench benchmark improvements.',
      submission_channel: 'dittobench_generator_upload',
      submission_url: 'https://dittobench.ai/generators',
      skill_repo_url: null,
      how_to_submit: ['Upload via ditto generator upload'],
      focus_areas: ['Un-regexable tasks'],
      instructions_markdown: '## Generator guide',
    },
    mac_runner_security: {
      title: 'Mac Runner Security',
      summary: 'Responsible-disclosure security fixes.',
      submission_channel: 'github_private_vulnerability_reporting',
      submission_url: 'https://github.com/ditto-assistant/mac-runner/security/advisories/new',
      skill_repo_url:
        'https://github.com/ditto-assistant/mac-runner/blob/main/.agents/skills/sn118-security-popi/SKILL.md',
      how_to_submit: ['Submit privately via GitHub PVR'],
      focus_areas: ['Tier 2 VM isolation'],
      instructions_markdown: '## Security guide',
    },
  },
}

describe('popi.service', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    delete process.env.DITTO_ADMIN_API_TOKEN
    delete process.env.DITTO_PLATFORM_API_URL
  })

  it('reads PoPI status, receipts, and capabilities from Platform admin API', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'

    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            settings_view: {
              version: 1,
              settings: { ...baseSettings, mode: 'shadow' },
              updated_by: 'peyton@heyditto.ai',
              updated_at: '2026-12-20T00:00:00Z',
              confirmation_hint: 'APPLY POPI SHADOW',
            },
            as_of: '2026-12-20T00:00:00Z',
            active_agent_receipts: 2,
            active_generator_receipts: 1,
            revoked_receipts: 0,
            capabilities_count: 3,
            gate_slice_active_submissions: 4,
            pending_tiebreaker_count: 1,
            pending_human_review_count: 0,
            accepted_unminted_count: 1,
            effective_bucket_shares: {
              agent_popi: 0.192,
              generator_pobi: 0.04,
              security_popi: 0.02,
              gate_slice: 0.096,
            },
            burn_fraction: 0.652,
            effective_burn_bps: 6520,
            bucket_utilization: {
              agent_popi: { active_load: 3, target: 10, utilization: 0.3, paid_bps: 1920, burned_bps: 4480 },
              generator_pobi: { active_load: 1, target: 4, utilization: 0.25, paid_bps: 400, burned_bps: 1200 },
              security_popi: { active_load: 1, target: 4, utilization: 0.25, paid_bps: 200, burned_bps: 600 },
              gate_slice: { active_load: 4, target: 5, utilization: 0.8, paid_bps: 960, burned_bps: 240 },
            },
            top_miners: [],
            shadow_vs_live_diff: [],
            shadow_l1_distance: 0.42,
            recent_audit: [],
            council_loop: {
              running: true,
              enabled: true,
              api_key_configured: true,
              interval_seconds: 30,
              max_per_tick: 10,
              concurrency: 3,
              last_skip_reason: null,
              last_tick_counters: { evaluated: 2, accepted: 1, rejected: 1 },
              backoff_count: 0,
            },
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], count: 0, limit: 25, offset: 0 }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], count: 0, limit: 50, offset: 0 }), { status: 200 }),
      )

    const status = await fetchPopiStatus('op@heyditto.ai')
    expect(status.settings_view.settings.mode).toBe('shadow')
    expect(status.active_agent_receipts).toBe(2)
    expect(status.burn_fraction).toBeCloseTo(0.652)
    expect(status.effective_burn_bps).toBe(6520)
    expect(status.bucket_utilization.agent_popi?.utilization).toBeCloseTo(0.3)
    expect(status.bucket_utilization.security_popi?.utilization).toBeCloseTo(0.25)
    expect(status.council_loop?.running).toBe(true)
    expect(status.council_loop?.api_key_configured).toBe(true)

    const receipts = await listPopiReceipts({ track: 'agent', limit: 25 })
    expect(receipts.count).toBe(0)

    const caps = await listPopiCapabilities({ track: 'generator' })
    expect(caps.count).toBe(0)

    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('/api/v1/admin/popi/receipts?')
    expect(String(fetchMock.mock.calls[2]?.[0])).toContain('/api/v1/admin/popi/capabilities?')
  })

  it('merges partial settings, attributes actor, and forwards writes', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'

    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            version: 0,
            settings: baseSettings,
            confirmation_hint: 'APPLY POPI OFF',
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            version: 1,
            settings: { ...baseSettings, mode: 'shadow', disable_continual_retests: true },
            updated_by: 'peyton@heyditto.ai',
            confirmation_hint: 'APPLY POPI SHADOW',
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ evaluation_id: 'ev-1', council_status: 'rejected' }), {
          status: 201,
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ receipt_id: 'rcpt-1', feature_slug: 'graph-recall' }), {
          status: 201,
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            slug: 'tool-idempotency-ledger',
            title: 'Tool Idempotency Ledger',
            track: 'agent',
            created_by: 'peyton@heyditto.ai',
          }),
          { status: 201 },
        ),
      )

    const updated = await setPopiSettings(
      {
        expectedVersion: 0,
        settings: {
          mode: 'shadow',
          disable_continual_retests: true,
          agent_target_active_credits: 12,
          security_popi_share_bps: 1000,
          security_target_active_credits: 5,
          agent_popi_share_bps: 6200,
          min_burn_bps: 500,
        },
        reason: 'Phase 1 cost cut + shadow mode',
        confirmation: 'APPLY POPI SHADOW',
      },
      'peyton@heyditto.ai',
    )
    expect(updated.version).toBe(1)
    const putBody = JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body))
    expect(putBody.actor).toBe('peyton@heyditto.ai')
    expect(putBody.settings.agent_popi_share_bps).toBe(6200)
    expect(putBody.settings.security_popi_share_bps).toBe(1000)
    expect(putBody.settings.security_target_active_credits).toBe(5)
    expect(putBody.settings.agent_target_active_credits).toBe(12)
    expect(putBody.settings.min_burn_bps).toBe(500)
    expect(putBody.settings.disable_continual_retests).toBe(true)

    const ev = await recordPopiEvaluation(
      {
        track: 'agent',
        submission_id: 'sub-1',
        miner_coldkey: 'ck1',
        miner_hotkey: 'hk1',
        source_sha256: 'a'.repeat(64),
        stage1_gate_passed: false,
        rejection_code: 'BELOW_RESEARCHABILITY_GATE',
      },
      'peyton@heyditto.ai',
    )
    expect(ev.council_status).toBe('rejected')

    const rcpt = await mintPopiReceipt(
      {
        track: 'agent',
        miner_coldkey: 'ck1',
        miner_hotkey: 'hk1',
        submission_id: 'sub-2',
        source_sha256: 'b'.repeat(64),
        feature_slug: 'graph-recall',
        feature_title: 'Graph Recall',
        feature_summary: 'Time-aware episodic recall.',
        impact_tier: 'T2',
        blog_post_url: 'https://heyditto.ai/blog/graph-recall',
        merge: { repo: 'example-org/example-repo', commit: '1'.repeat(40) },
        council_verdict: {
          consensus: 'unanimous_accept',
          votes: [
            {
              model_family: 'gemini',
              model_id: 'gemini-pro',
              verdict: 'accept',
              novelty: 5,
              generalizability: 4,
              product_fit: 5,
              impact_tier: 'T2',
              rationale: 'Novel generalizable episodic recall.',
            },
          ],
        },
        confirmation: 'MINT POPI RECEIPT graph-recall',
      },
      'peyton@heyditto.ai',
    )
    expect(rcpt.receipt_id).toBe('rcpt-1')

    const cap = await upsertPopiCapability(
      {
        slug: 'tool-idempotency-ledger',
        title: 'Tool Idempotency Ledger',
        summary: 'Turn-scoped 5-state tool delivery ledger preventing duplicate writes.',
        blog_post_url: 'https://heyditto.ai/blog/tool-idempotency-ledger',
        track: 'agent',
        shipped_at: '2026-12-20T00:00:00Z',
      },
      'peyton@heyditto.ai',
    )
    expect(cap.slug).toBe('tool-idempotency-ledger')
    const capBody = JSON.parse(String(fetchMock.mock.calls[4]?.[1]?.body))
    expect(capBody.actor).toBe('peyton@heyditto.ai')
    expect(capBody.slug).toBe('tool-idempotency-ledger')
    expect(String(fetchMock.mock.calls[4]?.[0])).toContain('/api/v1/admin/popi/capabilities')
  })

  it('rejects invalid upsertPopiCapability slugs and tracks', () => {
    expect(
      upsertPopiCapabilityInputSchema.safeParse({
        slug: 'Invalid Slug!',
        title: 'Bad Slug',
        summary: 'Summary.',
        blog_post_url: 'https://heyditto.ai/blog/bad',
        track: 'agent',
      }).success,
    ).toBe(false)

    expect(
      upsertPopiCapabilityInputSchema.safeParse({
        slug: 'valid-slug',
        title: 'Valid Capability',
        summary: 'Summary.',
        blog_post_url: 'https://heyditto.ai/blog/valid',
        track: 'mac_runner_security',
      }).success,
    ).toBe(true)
  })

  it('rejects partial/unknown tier_credits and invalid unanimous_accept verdicts', () => {
    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 0,
        settings: { tier_credits: { T1: 2 } },
        reason: 'Partial tier map should fail',
        confirmation: 'APPLY POPI OFF',
      }).success,
    ).toBe(false)

    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 0,
        settings: { tier_credits: { T1: 1, T2: 3, T3: 8, T4: 12 } },
        reason: 'Unknown tier key should fail',
        confirmation: 'APPLY POPI OFF',
      }).success,
    ).toBe(false)

    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 0,
        settings: { tier_credits: { T1: 1, T2: 4, T3: 10 } },
        reason: 'Complete tier map should pass',
        confirmation: 'APPLY POPI OFF',
      }).success,
    ).toBe(true)

    const baseMint = {
      track: 'agent' as const,
      miner_coldkey: 'ck1',
      miner_hotkey: 'hk1',
      submission_id: 'sub-2',
      source_sha256: 'b'.repeat(64),
      feature_slug: 'graph-recall',
      feature_title: 'Graph Recall',
      feature_summary: 'Time-aware episodic recall.',
      impact_tier: 'T2' as const,
      blog_post_url: 'https://heyditto.ai/blog/graph-recall',
      merge: { repo: 'example-org/example-repo', commit: '1'.repeat(40) },
      confirmation: 'MINT POPI RECEIPT graph-recall',
    }

    expect(
      mintPopiReceiptInputSchema.safeParse({
        ...baseMint,
        council_verdict: { consensus: 'unanimous_accept', votes: [] },
      }).success,
    ).toBe(false)

    expect(
      mintPopiReceiptInputSchema.safeParse({
        ...baseMint,
        council_verdict: {
          consensus: 'unanimous_accept',
          votes: [
            {
              model_family: 'openai',
              model_id: 'gpt-5',
              verdict: 'reject',
              novelty: 2,
              generalizability: 2,
              product_fit: 2,
              rationale: 'Not novel.',
            },
          ],
        },
      }).success,
    ).toBe(false)

    expect(
      mintPopiReceiptInputSchema.safeParse({
        ...baseMint,
        council_verdict: { consensus: 'human_override', votes: [] },
      }).success,
    ).toBe(true)
  })

  it('lists and retries PoPI evaluations and validates generator_semver', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'

    const evalId = '11111111-2222-4333-8444-555555555555'
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [{ evaluation_id: evalId, council_status: 'needs_human_review' }],
            count: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            evaluation_id: evalId,
            council_status: 'needs_human_review',
            superseded_at: '2026-12-23T00:00:00Z',
            superseded_by: 'peyton@heyditto.ai',
            superseded_reason: 'Pre-#3913 Gemini timeout left single vote',
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            receipt_id: 'rcpt-gen-1',
            feature_slug: 'calendar-conflict-sim',
            generator_semver: '20.1.0',
          }),
          { status: 201 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            slug: 'calendar-conflict-sim',
            title: 'Calendar Conflict Simulator',
            track: 'generator',
            generator_semver: '20.1.0',
          }),
          { status: 201 },
        ),
      )

    const evals = await listPopiEvaluations({
      track: 'agent',
      councilStatus: 'needs_human_review',
      submissionId: 'sub-timeout-1',
      minerColdkey: 'ck1',
      includeSuperseded: true,
      limit: 20,
      offset: 0,
    })
    expect(evals.count).toBe(1)
    const listUrl = String(fetchMock.mock.calls[0]?.[0])
    expect(listUrl).toContain('/api/v1/admin/popi/evaluations?')
    expect(listUrl).toContain('track=agent')
    expect(listUrl).toContain('council_status=needs_human_review')
    expect(listUrl).toContain('submission_id=sub-timeout-1')
    expect(listUrl).toContain('miner_coldkey=ck1')
    expect(listUrl).toContain('include_superseded=true')

    const retried = await retryPopiEvaluation(
      {
        evaluationId: evalId,
        reason: 'Pre-#3913 Gemini timeout left single vote',
        confirmation: `RETRY POPI EVALUATION ${evalId}`,
      },
      'peyton@heyditto.ai',
    )
    expect(retried.superseded_by).toBe('peyton@heyditto.ai')
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      `/api/v1/admin/popi/evaluations/${evalId}/retry`,
    )
    const retryBody = JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body))
    expect(retryBody).toEqual({
      reason: 'Pre-#3913 Gemini timeout left single vote',
      actor: 'peyton@heyditto.ai',
      confirmation: `RETRY POPI EVALUATION ${evalId}`,
    })

    // generator_semver forwarded cleanly on mintPopiReceipt and upsertPopiCapability
    const rcpt = await mintPopiReceipt(
      {
        track: 'generator',
        miner_coldkey: 'ck1',
        miner_hotkey: 'hk1',
        submission_id: 'sub-gen-1',
        source_sha256: 'c'.repeat(64),
        feature_slug: 'calendar-conflict-sim',
        feature_title: 'Calendar Conflict Simulator',
        feature_summary: 'Reusable failure-mode family.',
        impact_tier: 'T2',
        blog_post_url: 'https://heyditto.ai/blog/dittobench-20-1-0',
        merge: { repo: 'example-org/example-repo', commit: '2'.repeat(40) },
        council_verdict: { consensus: 'human_override', votes: [] },
        generator_semver: '20.1.0',
        confirmation: 'MINT POPI RECEIPT calendar-conflict-sim',
      },
      'peyton@heyditto.ai',
    )
    expect(rcpt.generator_semver).toBe('20.1.0')
    expect(JSON.parse(String(fetchMock.mock.calls[2]?.[1]?.body)).generator_semver).toBe('20.1.0')

    const cap = await upsertPopiCapability(
      {
        slug: 'calendar-conflict-sim',
        title: 'Calendar Conflict Simulator',
        summary: 'Reusable failure-mode family.',
        blog_post_url: 'https://heyditto.ai/blog/dittobench-20-1-0',
        track: 'generator',
        generator_semver: '20.1.0',
      },
      'peyton@heyditto.ai',
    )
    expect(cap.generator_semver).toBe('20.1.0')
    expect(JSON.parse(String(fetchMock.mock.calls[3]?.[1]?.body)).generator_semver).toBe('20.1.0')

    // Validation guards
    expect(listPopiEvaluationsInputSchema.safeParse({ councilStatus: 'bogus' }).success).toBe(false)
    expect(
      retryPopiEvaluationInputSchema.safeParse({
        evaluationId: 'not-a-uuid',
        reason: 'Long enough reason',
        confirmation: 'RETRY POPI EVALUATION not-a-uuid',
      }).success,
    ).toBe(false)
    expect(
      retryPopiEvaluationInputSchema.safeParse({
        evaluationId: evalId,
        reason: 'short',
        confirmation: `RETRY POPI EVALUATION ${evalId}`,
      }).success,
    ).toBe(false)
    expect(
      upsertPopiCapabilityInputSchema.safeParse({
        slug: 'gen-semver-check',
        title: 'Bad Semver',
        summary: 'Summary.',
        blog_post_url: 'https://heyditto.ai/blog/gen-semver-check',
        track: 'generator',
        generator_semver: 'v20.1.0',
      }).success,
    ).toBe(false)
    expect(
      mintPopiReceiptInputSchema.safeParse({
        track: 'generator',
        miner_coldkey: 'ck1',
        miner_hotkey: 'hk1',
        submission_id: 'sub-gen-2',
        source_sha256: 'c'.repeat(64),
        feature_slug: 'gen-semver-check',
        feature_title: 'Bad Semver',
        feature_summary: 'Summary.',
        impact_tier: 'T1',
        blog_post_url: 'https://heyditto.ai/blog/gen-semver-check',
        merge: { repo: 'example-org/example-repo', commit: '2'.repeat(40) },
        council_verdict: { consensus: 'human_override', votes: [] },
        generator_semver: '20.1',
        confirmation: 'MINT POPI RECEIPT gen-semver-check',
      }).success,
    ).toBe(false)
  })

  it('fetches PoPI tracks and updates one track guide & security_target_repos via CAS', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'

    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            mode: 'shadow',
            as_of: '2026-12-23T00:00:00Z',
            taper_curve: 'power_law',
            taper_tau_days: 30,
            taper_power_p: 1.5,
            taper_half_life_days: 45,
            burn_fraction: 0.5,
            effective_burn_bps: 5000,
            tier_credits: { T1: 1, T2: 3, T3: 8 },
            already_shipped_capabilities_url: '/api/v1/public/popi/capabilities',
            leaderboard_url: '/api/v1/public/popi/leaderboard',
            receipts_url: '/api/v1/public/popi/receipts',
            github_link_url: 'https://dittobench.ai/reviews',
            tracks: [{ track: 'mac_runner_security', target_repos: ['ditto-assistant/mac-runner'] }],
            tracks_by_id: {
              mac_runner_security: {
                track: 'mac_runner_security',
                target_repos: ['ditto-assistant/mac-runner'],
              },
            },
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            version: 2,
            settings: { ...baseSettings, mode: 'shadow' },
            confirmation_hint: 'APPLY POPI SHADOW',
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            version: 3,
            settings: {
              ...baseSettings,
              mode: 'shadow',
              security_target_repos: ['ditto-assistant/mac-runner', 'ditto-assistant/ditto-app'],
              track_instructions: {
                ...baseSettings.track_instructions,
                mac_runner_security: {
                  ...baseSettings.track_instructions.mac_runner_security,
                  focus_areas: ['Electron IPC isolation', 'VM escape prevention'],
                },
              },
            },
            updated_by: 'peyton@heyditto.ai',
            confirmation_hint: 'APPLY POPI SHADOW',
          }),
          { status: 200 },
        ),
      )

    const tracks = await fetchPopiTracks()
    expect(tracks.mode).toBe('shadow')
    expect(tracks.tracks_by_id.mac_runner_security?.target_repos).toEqual([
      'ditto-assistant/mac-runner',
    ])
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain('/api/v1/admin/popi/tracks')

    const updated = await updatePopiTrackInstructions(
      {
        expectedVersion: 2,
        track: 'mac_runner_security',
        instruction: {
          focus_areas: ['Electron IPC isolation', 'VM escape prevention'],
        },
        security_target_repos: ['ditto-assistant/mac-runner', 'ditto-assistant/ditto-app'],
        reason: 'Add ditto-app to security PoPI allowlist',
        confirmation: 'APPLY POPI SHADOW',
      },
      'peyton@heyditto.ai',
    )
    expect(updated.version).toBe(3)
    const putBody = JSON.parse(String(fetchMock.mock.calls[2]?.[1]?.body))
    expect(putBody.expected_version).toBe(2)
    expect(putBody.actor).toBe('peyton@heyditto.ai')
    expect(putBody.settings.security_target_repos).toEqual([
      'ditto-assistant/mac-runner',
      'ditto-assistant/ditto-app',
    ])
    // Existing track instructions on agent & generator remain intact, and untouched fields on security remain intact
    expect(putBody.settings.track_instructions.agent.title).toBe('Agent PoPI')
    expect(putBody.settings.track_instructions.mac_runner_security.title).toBe(
      'Mac Runner Security',
    )
    expect(putBody.settings.track_instructions.mac_runner_security.focus_areas).toEqual([
      'Electron IPC isolation',
      'VM escape prevention',
    ])

    // Accepts partial single-track track_instructions patch on set_popi_settings
    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 2,
        settings: {
          track_instructions: {
            mac_runner_security: {
              focus_areas: ['Electron IPC isolation'],
            },
          },
        },
        reason: 'Partial single-track guide update should parse cleanly',
        confirmation: 'APPLY POPI SHADOW',
      }).success,
    ).toBe(true)

    // Rejects invalid repo format
    expect(
      updatePopiTrackInstructionsInputSchema.safeParse({
        expectedVersion: 2,
        track: 'mac_runner_security',
        instruction: { title: 'Updated' },
        security_target_repos: ['not-a-valid-repo'],
        reason: 'Invalid repo format should fail',
        confirmation: 'APPLY POPI SHADOW',
      }).success,
    ).toBe(false)
  })

  it('records and lists impact results, and merges partial impact thresholds', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'
    const thresholds = {
      owner_confirmed: true,
      min_sample_size: 1000,
      min_confidence_level: 0.95,
      min_gain: 0.02,
      max_neutral_drop: 0.01,
      min_blind_comparisons: 100,
      min_blind_preference: 0.6,
    }
    const view = {
      version: 3,
      settings: { ...baseSettings, impact_thresholds: thresholds },
      confirmation_hint: 'APPLY POPI OFF',
    }
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(Response.json({ outcome: 'gain', mintable: true }, { status: 201 }))
      .mockResolvedValueOnce(Response.json({ items: [], count: 0, limit: 50, offset: 0 }))
      .mockResolvedValueOnce(Response.json(view))
      .mockResolvedValueOnce(Response.json(view))
      .mockResolvedValueOnce(Response.json(view))
      .mockResolvedValueOnce(Response.json(view))

    const input = {
      evaluation_id: '11111111-2222-4333-8444-555555555555',
      feature_slug: 'graph-recall',
      metric: 'answer_correctness',
      sample_size: 2000,
      off_value: 0.7,
      on_value: 0.74,
      interval_low: 0.02,
      interval_high: 0.06,
      eval_set_commitment: 'e'.repeat(64),
      code_revision: 'c'.repeat(40),
      confirmation: 'RECORD POPI IMPACT graph-recall',
    }
    await recordPopiImpact(input, 'op@heyditto.ai')
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body))).toEqual({
      ...input,
      confidence_level: 0.95,
      actor: 'op@heyditto.ai',
    })
    // The operator supplies numbers, never the outcome.
    await expect(
      recordPopiImpact({ ...input, outcome: 'gain' }, 'op@heyditto.ai'),
    ).rejects.toThrow()
    // Inverted bounds stop here instead of failing the database constraint.
    await expect(
      recordPopiImpact(
        { ...input, interval_low: 0.0400001, interval_high: 0.0399999 },
        'op@heyditto.ai',
      ),
    ).rejects.toThrow('interval_low must not be above interval_high')
    expect(fetchMock).toHaveBeenCalledTimes(1)

    await listPopiImpact({ submissionId: 'sub-1', featureSlug: 'graph-recall' })
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      '/api/v1/admin/popi/impact?limit=50&offset=0&include_superseded=true&submission_id=sub-1&feature_slug=graph-recall',
    )

    await setPopiSettings(
      {
        expectedVersion: 3,
        settings: { impact_thresholds: { min_gain: 0.03 } },
        reason: 'Raise the smallest gain',
        confirmation: 'APPLY POPI OFF',
      },
      'op@heyditto.ai',
    )
    expect(
      JSON.parse(String(fetchMock.mock.calls[3]?.[1]?.body)).settings.impact_thresholds,
    ).toEqual({ ...thresholds, min_gain: 0.03, owner_confirmed: false })

    await setPopiSettings(
      {
        expectedVersion: 3,
        settings: { impact_thresholds: { min_gain: 0.03, owner_confirmed: true } },
        reason: 'Owner approved the new gain',
        confirmation: 'APPLY POPI OFF',
      },
      'op@heyditto.ai',
    )
    expect(
      JSON.parse(String(fetchMock.mock.calls[5]?.[1]?.body)).settings.impact_thresholds,
    ).toEqual({ ...thresholds, min_gain: 0.03 })
  })

  it('fetches PoPI economics, pending candidates, infra costs, and updates infra schedule + desktop manual_local evaluations', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    process.env.DITTO_PLATFORM_API_URL = 'https://platform.test'

    const economicsFixture = {
      window: 'since_popi_enforce',
      window_start: '2026-12-20T00:00:00Z',
      window_end: '2026-12-23T00:00:00Z',
      window_hours: 72,
      popi_enforced_at: '2026-12-20T00:00:00Z',
      tao_usd: 400,
      tao_usd_source: 'operator_override',
      tao_usd_observed_at: '2026-12-23T00:00:00Z',
      fee_revenue: {
        total_fees_rao: 2_000_000_000,
        total_fees_tao: 2,
        total_fees_usd_micros: 800_000_000,
        agent_uploads_count: 10,
        agent_uploads_rao: 1_500_000_000,
        generator_uploads_count: 2,
        generator_uploads_rao: 400_000_000,
        readmissions_count: 1,
        readmissions_rao: 100_000_000,
        other_count: 0,
        other_rao: 0,
        buyback_obligation_rao: 400_000_000,
        buyback_obligation_usd_micros: 160_000_000,
        net_retained_fees_rao: 1_600_000_000,
        net_retained_fees_tao: 1.6,
        net_retained_fees_usd_micros: 640_000_000,
      },
      variable_costs: {
        hosted_inference: {
          grants_count: 12,
          chat_calls: 100,
          chat_prompt_tokens: 10000,
          chat_completion_tokens: 5000,
          chat_cost_microusd: 50_000_000,
          embedding_calls: 20,
          embedding_tokens: 4000,
          embedding_cost_microusd: 2_000_000,
          decision_calls: 10,
          decision_tokens: 2000,
          decision_cost_microusd: 3_000_000,
          seed_chat_platform_calls: 5,
          seed_chat_platform_tokens: 1000,
          seed_chat_platform_cost_microusd: 5_000_000,
          seed_chat_miner_paid_calls: 4,
          seed_chat_miner_paid_tokens: 800,
          seed_chat_miner_paid_cost_microusd: 4_000_000,
          platform_actual_cost_microusd: 60_000_000,
          miner_paid_seed_cost_microusd: 4_000_000,
          ledger_cost_microusd: 65_000_000,
          by_purpose: [],
        },
        council_llm: {
          evaluations_count: 3,
          total_votes: 9,
          metered_votes: 6,
          unmetered_votes: 3,
          prompt_tokens: 25000,
          completion_tokens: 4000,
          reasoning_tokens: 1000,
          total_cost_microusd: 1_200_000,
          cash_cost_microusd: 1_200_000,
          by_billing_mode: [],
          by_model_family: [],
        },
        cathedral_eval: {
          bundles_count: 2,
          accepted_bundles_count: 2,
          unmetered_bundles_count: 0,
          total_cost_microusd: 800_000,
        },
        total_variable_cost_actual_microusd: 62_000_000,
        total_variable_cost_ledger_microusd: 67_000_000,
      },
      variable_profit: {
        variable_profit_actual_usd_micros: 578_000_000,
        variable_margin_actual_bps: 9031,
        variable_profit_ledger_usd_micros: 573_000_000,
        variable_margin_ledger_bps: 8953,
      },
      fixed_infra: {
        revision: 1,
        configured: true,
        monthly_total_usd_micros: 1_500_000_000,
        prorated_window_usd_micros: 150_000_000,
        items: [
          {
            key: 'hetzner_screeners',
            label: 'Hetzner screeners',
            category: 'screener',
            monthly_usd_micros: 1_500_000_000,
            notes: 'AX102 fleet',
            active: true,
          },
        ],
      },
      net_profit: {
        excludes_unconfigured_fixed_infra: false,
        net_profit_actual_usd_micros: 428_000_000,
        net_margin_actual_bps: 6688,
        net_profit_ledger_usd_micros: 423_000_000,
        net_margin_ledger_bps: 6609,
      },
      deferred_liability: {
        paid_unscored_agents_count: 2,
        paid_unscored_generators_count: 1,
        agent_median_cost_microusd: 5_000_000,
        generator_median_cost_microusd: 2_000_000,
        estimated_agent_liability_microusd: 10_000_000,
        estimated_generator_liability_microusd: 2_000_000,
        total_estimated_liability_microusd: 12_000_000,
        basis_note: 'Trailing 14d median completed grant cost.',
      },
      pre_vs_post_popi: {
        available: true,
        pre_popi: {
          window_start: '2026-12-17T00:00:00Z',
          window_end: '2026-12-20T00:00:00Z',
          window_hours: 72,
          daily_fees_rao: 1_000_000_000,
          daily_fees_usd_micros: 400_000_000,
          daily_hosted_inference_actual_microusd: 100_000_000,
          daily_hosted_inference_ledger_microusd: 110_000_000,
        },
        post_popi: {
          window_start: '2026-12-20T00:00:00Z',
          window_end: '2026-12-23T00:00:00Z',
          window_hours: 72,
          daily_fees_rao: 666_666_667,
          daily_fees_usd_micros: 266_666_667,
          daily_hosted_inference_actual_microusd: 20_000_000,
          daily_hosted_inference_ledger_microusd: 21_666_667,
        },
        daily_fees_pct_change: -33.3,
        daily_hosted_inference_actual_pct_change: -80.0,
        daily_hosted_inference_ledger_pct_change: -80.3,
      },
      popi_context: {
        mode: 'enforce',
        effective_burn_bps: 4000,
        active_agent_receipts: 3,
        active_generator_receipts: 1,
        active_security_receipts: 0,
        gate_slice_active_submissions: 5,
        council_loop_enabled: false,
      },
    }

    const infraViewFixture = {
      revision: 1,
      configured: true,
      monthly_total_usd_micros: 1_500_000_000,
      items: [
        {
          key: 'hetzner_screeners',
          label: 'Hetzner screeners',
          category: 'screener',
          monthly_usd_micros: 1_500_000_000,
          notes: 'AX102 fleet',
          active: true,
        },
      ],
      updated_by: 'peyton@heyditto.ai',
      updated_at: '2026-12-23T00:00:00Z',
      confirmation_hint: INFRA_COST_CONFIRMATION,
      recent_revisions: [],
    }

    const pendingFixture = {
      as_of: '2026-12-23T00:00:00Z',
      mode: 'enforce',
      council_loop_enabled: false,
      items: [
        {
          track: 'agent',
          submission_id: 'sub-pending-1',
          miner_coldkey: '5Coldkey',
          miner_hotkey: '5Hotkey',
          source_sha256: 'c'.repeat(64),
          stage1_score: 0.82,
          submitted_at: '2026-12-23T00:00:00Z',
          finalized_at: '2026-12-23T00:30:00Z',
          agent_name: 'memory-agent',
          agent_version: 4,
          generator_module: null,
          is_retry: true,
          prior_superseded_evaluation_ids: ['11111111-1111-4111-8111-111111111111'],
        },
      ],
      count: 1,
    }

    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify(economicsFixture), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(economicsFixture), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(infraViewFixture), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...infraViewFixture, revision: 2 }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify(pendingFixture), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            evaluation_id: 'ev-local-1',
            council_status: 'accepted',
            council_billing_mode: 'manual_local',
            council_cost_microusd: 0,
          }),
          { status: 201 },
        ),
      )

    const customEcon = await fetchPopiEconomics({
      window: 'custom',
      since: '2026-12-23T00:00:00Z',
      until: '2026-12-23T12:00:00Z',
    })
    expect(customEcon.window).toBe('since_popi_enforce')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      '/api/v1/admin/popi/economics?window=custom&since=2026-12-23T00%3A00%3A00Z&until=2026-12-23T12%3A00%3A00Z',
    )

    const econ = await fetchPopiEconomics({ window: 'since_popi_enforce', tao_usd: 400 })
    expect(econ.variable_costs.hosted_inference.platform_actual_cost_microusd).toBe(60_000_000)
    expect(econ.popi_context.council_loop_enabled).toBe(false)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      '/api/v1/admin/popi/economics?window=since_popi_enforce&tao_usd=400',
    )

    const infra = await fetchSn118InfraCosts()
    expect(infra.revision).toBe(1)

    const savedInfra = await setSn118InfraCosts(
      {
        expectedRevision: 1,
        items: infraViewFixture.items,
        configured: true,
        reason: 'Update monthly Hetzner screener server costs',
        confirmation: INFRA_COST_CONFIRMATION,
      },
      'peyton@heyditto.ai',
    )
    expect(savedInfra.revision).toBe(2)
    const infraPutBody = JSON.parse(String(fetchMock.mock.calls[3]?.[1]?.body))
    expect(infraPutBody.expected_revision).toBe(1)
    expect(infraPutBody.actor).toBe('peyton@heyditto.ai')

    const pending = await listPopiPendingCandidates({
      track: 'agent',
      limit: 25,
      cursor: 'abc-cursor',
    })
    expect(pending.count).toBe(1)
    expect(pending.council_loop_enabled).toBe(false)
    expect(pending.items[0]?.prior_superseded_evaluation_ids).toEqual([
      '11111111-1111-4111-8111-111111111111',
    ])
    expect(String(fetchMock.mock.calls[4]?.[0])).toContain(
      '/api/v1/admin/popi/pending-candidates?limit=25&track=agent&cursor=abc-cursor',
    )

    const manualEval = await recordPopiEvaluation(
      {
        track: 'agent',
        submission_id: 'sub-pending-1',
        miner_coldkey: '5Coldkey',
        miner_hotkey: '5Hotkey',
        source_sha256: 'c'.repeat(64),
        stage1_gate_passed: true,
        stage1_score: 0.82,
        council_billing_mode: 'manual_local',
        council_votes: [
          {
            model_family: 'openai',
            model_id: 'gpt-5',
            verdict: 'accept',
            novelty: 5,
            generalizability: 5,
            product_fit: 4,
            impact_tier: 'T2',
            rationale: 'Clean generalizable retrieval improvement.',
            prompt_tokens: 12000,
            completion_tokens: 900,
            cost_microusd: 0,
            cost_source: 'manual_local',
            billing_mode: 'manual_local',
          },
        ],
      },
      'peyton@heyditto.ai',
    )
    expect(manualEval.council_billing_mode).toBe('manual_local')
    const evalPostBody = JSON.parse(String(fetchMock.mock.calls[5]?.[1]?.body))
    expect(evalPostBody.council_billing_mode).toBe('manual_local')
    expect(evalPostBody.council_votes[0].prompt_tokens).toBe(12000)

    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 1,
        settings: { council_loop_enabled: false },
        reason: 'Pause hosted cloud council loop for desktop T3 review',
        confirmation: 'APPLY POPI ENFORCE',
      }).success,
    ).toBe(true)

    const partialSlaPatch = setPopiSettingsInputSchema.parse({
      expectedVersion: 1,
      settings: { council_loop_enabled: false },
      reason: 'Ensure omitted SLA auto-credit fields stay undefined in partial patch',
      confirmation: 'APPLY POPI ENFORCE',
    })
    expect(partialSlaPatch.settings.sla_auto_credit_enabled).toBeUndefined()
    expect(partialSlaPatch.settings.sla_auto_credit_wait_hours).toBeUndefined()
    expect(partialSlaPatch.settings.sla_auto_credit_daily_cap).toBeUndefined()

    expect(
      setPopiSettingsInputSchema.safeParse({
        expectedVersion: 1,
        settings: {
          sla_auto_credit_enabled: true,
          sla_auto_credit_wait_hours: 48,
          sla_auto_credit_daily_cap: 25,
        },
        reason: 'Enable automated >48h SLA upload-credit policy',
        confirmation: 'APPLY POPI ENFORCE',
      }).success,
    ).toBe(true)

    expect(
      setSn118InfraCostsInputSchema.safeParse({
        expectedRevision: 0,
        items: [{ key: 'INVALID KEY', label: 'Bad', category: 'other', monthly_usd_micros: 100 }],
        reason: 'Invalid slug key should fail',
        confirmation: INFRA_COST_CONFIRMATION,
      }).success,
    ).toBe(false)
  })

  it('mints without shipping details and sends only the fields an update names', async () => {
    const minted = mintPopiReceiptInputSchema.parse({
      track: 'agent',
      miner_coldkey: 'ck1',
      miner_hotkey: 'hk1',
      submission_id: 'sub-2',
      source_sha256: 'b'.repeat(64),
      feature_slug: 'graph-recall',
      feature_title: 'Graph Recall',
      feature_summary: 'Time-aware episodic recall.',
      impact_tier: 'T2',
      council_verdict: { consensus: 'human_override' },
      confirmation: 'MINT POPI RECEIPT graph-recall',
    })
    expect(minted).not.toHaveProperty('shipped_at')
    expect(minted).not.toHaveProperty('blog_post_url')

    const receiptId = '11111111-2222-4333-8444-555555555555'
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi
      .fn()
      .mockResolvedValue(Response.json({ receipt_id: receiptId, version: 3 }))
    vi.stubGlobal('fetch', fetchMock)
    await updatePopiReceipt(
      {
        receiptId,
        expectedVersion: 2,
        shipped_at: null,
        reason: 'The flag was turned off again',
        confirmation: `UPDATE POPI RECEIPT ${receiptId}`,
      },
      'op@heyditto.ai',
    )
    const [url, init] = fetchMock.mock.calls[0]!
    expect(String(url)).toContain(`/api/v1/admin/popi/receipts/${receiptId}/update`)
    expect(JSON.parse(String(init.body))).toEqual({
      expected_version: 2,
      shipped_at: null,
      reason: 'The flag was turned off again',
      confirmation: `UPDATE POPI RECEIPT ${receiptId}`,
      actor: 'op@heyditto.ai',
    })
    expect(
      updatePopiReceiptInputSchema.safeParse({
        receiptId,
        expectedVersion: 2,
        impact_tier: 'T3',
        reason: 'Not an updatable field',
        confirmation: `UPDATE POPI RECEIPT ${receiptId}`,
      }).success,
    ).toBe(false)
  })

  it('computes the merge proof and never forwards the repo or commit', async () => {
    const merge = {
      repo: 'Example-Org/example-repo',
      commit: '0123456789ABCDEF0123456789abcdef01234567',
    }
    // printf 'example-org/example-repo:0123456789abcdef0123456789abcdef01234567' | shasum -a 256
    const digest = 'f849777b7bbf13e5d0042274a3d069fd5f4f5d53bb24b74dff3e1a654526f72e'
    process.env.DITTO_ADMIN_API_TOKEN = 'secret'
    const fetchMock = vi.fn(async () => Response.json({ receipt_id: 'r', version: 2 }))
    vi.stubGlobal('fetch', fetchMock)
    const body = (call: number) =>
      JSON.parse(String((fetchMock.mock.calls[call] as unknown as [string, RequestInit])[1].body))
    const receiptId = '11111111-2222-4333-8444-555555555555'
    const update = {
      receiptId,
      expectedVersion: 1,
      reason: 'The change was merged',
      confirmation: `UPDATE POPI RECEIPT ${receiptId}`,
    }
    await updatePopiReceipt({ ...update, merge }, 'op@heyditto.ai')
    await updatePopiReceipt({ ...update, merge: null }, 'op@heyditto.ai')
    await updatePopiReceipt({ ...update, shipped_at: null }, 'op@heyditto.ai')
    const mint = {
      track: 'agent',
      miner_coldkey: 'ck1',
      miner_hotkey: 'hk1',
      submission_id: 'sub-2',
      source_sha256: 'b'.repeat(64),
      feature_slug: 'graph-recall',
      feature_title: 'Graph Recall',
      feature_summary: 'Time-aware episodic recall.',
      impact_tier: 'T2',
      council_verdict: { consensus: 'human_override' },
      confirmation: 'MINT POPI RECEIPT graph-recall',
    }
    await mintPopiReceipt({ ...mint, merge }, 'op@heyditto.ai')

    expect(body(0).private_merge_attestation_sha).toBe(digest)
    expect(body(1).private_merge_attestation_sha).toBeNull()
    expect(body(2)).not.toHaveProperty('private_merge_attestation_sha')
    expect(body(3).private_merge_attestation_sha).toBe(digest)
    for (const call of [0, 1, 3]) {
      expect(body(call)).not.toHaveProperty('merge')
      expect(JSON.stringify(body(call)).toLowerCase()).not.toContain('example-repo')
    }

    // A short commit or a digest typed by hand is refused.
    for (const bad of [
      { merge: { ...merge, commit: '0123456' } },
      { merge: { ...merge, repo: 'example-repo' } },
      { private_merge_attestation_sha: digest },
    ]) {
      expect(updatePopiReceiptInputSchema.safeParse({ ...update, ...bad }).success).toBe(false)
      expect(mintPopiReceiptInputSchema.safeParse({ ...mint, ...bad }).success).toBe(false)
    }
  })
})
