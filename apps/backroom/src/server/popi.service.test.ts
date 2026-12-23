import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  listPopiEvaluationsInputSchema,
  mintPopiReceiptInputSchema,
  retryPopiEvaluationInputSchema,
  setPopiSettingsInputSchema,
  updatePopiTrackInstructionsInputSchema,
  upsertPopiCapabilityInputSchema,
} from '../lib/popi.schemas'
import {
  fetchPopiStatus,
  fetchPopiTracks,
  listPopiCapabilities,
  listPopiEvaluations,
  listPopiImpact,
  listPopiReceipts,
  mintPopiReceipt,
  recordPopiEvaluation,
  recordPopiImpact,
  retryPopiEvaluation,
  setPopiSettings,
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

    const status = await fetchPopiStatus()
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
        private_merge_attestation_sha: '1'.repeat(64),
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
      private_merge_attestation_sha: '1'.repeat(64),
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
        private_merge_attestation_sha: '2'.repeat(64),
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
        private_merge_attestation_sha: '2'.repeat(64),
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
})
