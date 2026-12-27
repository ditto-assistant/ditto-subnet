import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  fetchMacComputeSettings,
  fetchMacComputeStatus,
  listMacComputeNodes,
  setMacComputeSettings,
} from './mac-compute.service'

const V126_SHA = '04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201'

const DEFAULT_SCORING_PARAMS = {
  capacity_gflops_weight: 0.45,
  capacity_ram_weight: 0.3,
  capacity_slot_weight: 0.25,
  capacity_max_gflops_norm: 6.0,
  capacity_max_ram_norm: 8.0,
  capacity_max_slot_norm: 1.0,
  capacity_slot_avail_floor: 0.5,
  tier2_mdm_bonus: 1.05,
  uptime_24h_weight: 0.35,
  uptime_7d_weight: 0.65,
  uptime_streak_ramp_hours: 72.0,
  uptime_streak_floor: 0.45,
  uptime_restart_penalty_rate: 0.12,
  uptime_restart_floor: 0.25,
  uptime_floor: 0.15,
  network_latency_weight: 0.35,
  network_jitter_weight: 0.15,
  network_upload_weight: 0.3,
  network_download_weight: 0.2,
  network_latency_good_ms: 25.0,
  network_latency_bad_ms: 250.0,
  network_jitter_good_ms: 5.0,
  network_jitter_bad_ms: 60.0,
  network_upload_target_mbps: 500.0,
  network_download_target_mbps: 500.0,
  network_unprobed_factor: 0.65,
  network_floor: 0.2,
  network_ewma_alpha: 0.3,
  reliability_node_lost_slash: 0.45,
  reliability_node_lost_halflife_hours: 72.0,
  reliability_failed_start_penalty: 0.08,
  reliability_failed_start_halflife_hours: 24.0,
  reliability_completion_bonus_cap: 0.1,
  reliability_completion_bonus_step: 0.005,
  reliability_floor: 0.05,
  probe_floor: 0.25,
  probe_unprobed_base: 0.75,
  hotkey_diminishing_returns_start: 8,
  hotkey_diminishing_returns_exponent: 0.85,
}

const DEFAULT_SETTINGS = {
  mode: 'shadow' as const,
  shadow_emission_share_bps: 1000,
  expected_team_id: 'HS4W876DT9',
  allowed_binary_sha256s: [V126_SHA],
  require_strict_mdm: false,
  min_tier: 'tier2' as const,
  scoring_params: DEFAULT_SCORING_PARAMS,
}

const originalToken = process.env.DITTO_ADMIN_API_TOKEN

afterEach(() => {
  vi.unstubAllGlobals()
  if (originalToken === undefined) delete process.env.DITTO_ADMIN_API_TOKEN
  else process.env.DITTO_ADMIN_API_TOKEN = originalToken
})

describe('mac-compute.service', () => {
  it('fetches status with IM v2 scoring_params and lists filtered nodes', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-admin-token'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          mode: 'shadow',
          live_emissions_active: false,
          shadow_emission_share_bps: 1000,
          live_emission_share_bps: 0,
          expected_team_id: 'HS4W876DT9',
          allowed_binary_sha256s: [V126_SHA],
          require_strict_mdm: false,
          min_tier: 'tier2',
          scoring_params: DEFAULT_SCORING_PARAMS,
          settings_version: 2,
          as_of: '2026-12-21T12:00:00Z',
          total_nodes: 2,
          active_nodes: 2,
          active_tier2_nodes: 2,
          active_strict_mdm_nodes: 0,
          ditto_desktop_nodes: 1,
          standalone_miner_nodes: 1,
          total_vm_slots: 4,
          available_vm_slots: 3,
          total_metal_gflops: 27300,
          total_probe_receipts: 2,
          passed_probe_receipts: 2,
          total_lease_outcomes: 12,
          total_lease_node_lost: 1,
          total_shadow_weight_bps: 1000,
          total_live_weight_bps: 0,
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          items: [
            {
              node_id: 'node-abc',
              tier2_eligible: true,
              shadow_weight_bps: 600,
              score_breakdown: {
                formula_version: 'v2',
                capacity_factor: 1.25,
                uptime_factor: 0.95,
                network_factor: 0.98,
                reliability_factor: 1.05,
                probe_factor: 1.0,
                composite_score: 1.22,
              },
            },
          ],
          count: 1,
          limit: 25,
          offset: 0,
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const status = await fetchMacComputeStatus()
    expect(status.mode).toBe('shadow')
    expect(status.live_emissions_active).toBe(false)
    expect(status.total_live_weight_bps).toBe(0)
    expect(status.active_tier2_nodes).toBe(2)
    expect(status.total_lease_outcomes).toBe(12)
    expect(status.total_lease_node_lost).toBe(1)
    expect(status.scoring_params?.reliability_node_lost_slash).toBe(0.45)

    const page = await listMacComputeNodes({
      source: 'ditto_desktop_sidecar',
      tier2Only: true,
      limit: 25,
    })
    expect(page.count).toBe(1)
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain(
      '/api/v1/admin/mac-compute/nodes?',
    )
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('source=ditto_desktop_sidecar')
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain('tier2_only=true')
  })

  it('fetches settings with audit revision history', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-admin-token'
    const fetchMock = vi.fn().mockResolvedValueOnce(
      Response.json({
        version: 2,
        settings: DEFAULT_SETTINGS,
        live_emissions_active: false,
        updated_by: 'peyton@omniaura.ai',
        updated_at: '2026-12-21T16:00:00Z',
        confirmation_hint: 'APPLY MAC COMPUTE SHADOW',
        history: [
          {
            version: 2,
            settings: DEFAULT_SETTINGS,
            reason: 'Tune node_lost slash for IM v2 shadow calibration',
            actor: 'peyton@omniaura.ai',
            created_at: '2026-12-21T16:00:00Z',
          },
        ],
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const view = await fetchMacComputeSettings({ historyLimit: 10 })
    expect(view.version).toBe(2)
    expect(view.live_emissions_active).toBe(false)
    expect(view.history).toHaveLength(1)
    expect(view.history[0]?.actor).toBe('peyton@omniaura.ai')
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      '/api/v1/admin/mac-compute/settings?history_limit=10',
    )
  })

  it('deep-merges partial scoring_params with current CAS view and sends actor header', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-admin-token'
    const updatedScoring = {
      ...DEFAULT_SCORING_PARAMS,
      reliability_node_lost_slash: 0.6,
      network_upload_weight: 0.35,
    }
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          version: 0,
          settings: DEFAULT_SETTINGS,
          live_emissions_active: false,
          confirmation_hint: 'APPLY MAC COMPUTE SHADOW',
          history: [],
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          version: 1,
          settings: {
            ...DEFAULT_SETTINGS,
            require_strict_mdm: true,
            scoring_params: updatedScoring,
          },
          live_emissions_active: false,
          updated_by: 'peyton@omniaura.ai',
          confirmation_hint: 'APPLY MAC COMPUTE SHADOW',
          history: [
            {
              version: 1,
              settings: {
                ...DEFAULT_SETTINGS,
                require_strict_mdm: true,
                scoring_params: updatedScoring,
              },
              reason: 'Tighten node_lost slash and upload weight in shadow mode',
              actor: 'peyton@omniaura.ai',
              created_at: '2026-12-21T16:10:00Z',
            },
          ],
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const updated = await setMacComputeSettings(
      {
        expectedVersion: 0,
        settings: {
          require_strict_mdm: true,
          scoring_params: {
            reliability_node_lost_slash: 0.6,
            network_upload_weight: 0.35,
          },
        },
        reason: 'Tighten node_lost slash and upload weight in shadow mode',
        confirmation: 'APPLY MAC COMPUTE SHADOW',
      },
      'peyton@omniaura.ai',
    )
    expect(updated.version).toBe(1)
    expect(updated.live_emissions_active).toBe(false)
    expect(updated.settings.mode).toBe('shadow')
    expect(updated.settings.require_strict_mdm).toBe(true)
    expect(updated.settings.scoring_params?.reliability_node_lost_slash).toBe(0.6)
    expect(updated.history).toHaveLength(1)

    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(url).toContain('/api/v1/admin/mac-compute/settings')
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('X-Admin-Actor')).toBe('peyton@omniaura.ai')
    const body = JSON.parse(String(init.body))
    expect(body.settings.mode).toBe('shadow')
    expect(body.settings.expected_team_id).toBe('HS4W876DT9')
    expect(body.settings.scoring_params.reliability_node_lost_slash).toBe(0.6)
    expect(body.settings.scoring_params.network_upload_weight).toBe(0.35)
    // Unpatched scoring_params fields are preserved via deep merge
    expect(body.settings.scoring_params.uptime_7d_weight).toBe(0.65)
    expect(body.settings.scoring_params.reliability_node_lost_halflife_hours).toBe(72.0)
  })

  it('rejects out-of-range scoring_params before hitting Platform', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      setMacComputeSettings(
        {
          expectedVersion: 0,
          settings: {
            scoring_params: {
              reliability_node_lost_slash: 1.5,
            },
          },
          reason: 'Invalid out-of-range slash rate test',
          confirmation: 'APPLY MAC COMPUTE SHADOW',
        },
        'peyton@omniaura.ai',
      ),
    ).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
