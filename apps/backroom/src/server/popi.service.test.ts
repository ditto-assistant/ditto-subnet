import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  fetchPopiStatus,
  listPopiCapabilities,
  listPopiReceipts,
  mintPopiReceipt,
  recordPopiEvaluation,
  setPopiSettings,
} from './popi.service'

const baseSettings = {
  mode: 'off',
  hybrid_popi_share_bps: 5000,
  agent_popi_share_bps: 7200,
  generator_pobi_share_bps: 1600,
  gate_slice_share_bps: 1200,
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
            effective_bucket_shares: { agent_popi: 0.72, generator_pobi: 0.16, gate_slice: 0.12 },
            top_miners: [],
            shadow_vs_live_diff: [],
            shadow_l1_distance: 0.42,
            recent_audit: [],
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

    const updated = await setPopiSettings(
      {
        expectedVersion: 0,
        settings: { mode: 'shadow', disable_continual_retests: true },
        reason: 'Phase 1 cost cut + shadow mode',
        confirmation: 'APPLY POPI SHADOW',
      },
      'peyton@heyditto.ai',
    )
    expect(updated.version).toBe(1)
    const putBody = JSON.parse(String(fetchMock.mock.calls[1]?.[1]?.body))
    expect(putBody.actor).toBe('peyton@heyditto.ai')
    expect(putBody.settings.agent_popi_share_bps).toBe(7200)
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
        council_verdict: { consensus: 'unanimous_accept', votes: [] },
        confirmation: 'MINT POPI RECEIPT graph-recall',
      },
      'peyton@heyditto.ai',
    )
    expect(rcpt.receipt_id).toBe('rcpt-1')
  })
})
