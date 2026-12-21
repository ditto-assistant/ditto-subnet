import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  fetchMacComputeStatus,
  listMacComputeNodes,
  setMacComputeSettings,
} from './mac-compute.service'

const V126_SHA = '04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201'

const DEFAULT_SETTINGS = {
  mode: 'shadow' as const,
  shadow_emission_share_bps: 1000,
  expected_team_id: 'HS4W876DT9',
  allowed_binary_sha256s: [V126_SHA],
  require_strict_mdm: false,
  min_tier: 'tier2' as const,
}

const originalToken = process.env.DITTO_ADMIN_API_TOKEN

afterEach(() => {
  vi.unstubAllGlobals()
  if (originalToken === undefined) delete process.env.DITTO_ADMIN_API_TOKEN
  else process.env.DITTO_ADMIN_API_TOKEN = originalToken
})

describe('mac-compute.service', () => {
  it('fetches status and lists filtered nodes', async () => {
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
          settings_version: 0,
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
          total_shadow_weight_bps: 1000,
          total_live_weight_bps: 0,
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          items: [{ node_id: 'node-abc', tier2_eligible: true, shadow_weight_bps: 600 }],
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

  it('merges partial settings with current CAS view and sends actor header', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-admin-token'
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          version: 0,
          settings: DEFAULT_SETTINGS,
          live_emissions_active: false,
          confirmation_hint: 'APPLY MAC COMPUTE SHADOW',
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          version: 1,
          settings: { ...DEFAULT_SETTINGS, require_strict_mdm: true },
          live_emissions_active: false,
          updated_by: 'peyton@omniaura.ai',
          confirmation_hint: 'APPLY MAC COMPUTE SHADOW',
        }),
      )
    vi.stubGlobal('fetch', fetchMock)

    const updated = await setMacComputeSettings(
      {
        expectedVersion: 0,
        settings: { require_strict_mdm: true },
        reason: 'Enable strict MDM for colo Mac fleet rollout',
        confirmation: 'APPLY MAC COMPUTE SHADOW',
      },
      'peyton@omniaura.ai',
    )
    expect(updated.version).toBe(1)
    expect(updated.settings.require_strict_mdm).toBe(true)
    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(url).toContain('/api/v1/admin/mac-compute/settings')
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('X-Admin-Actor')).toBe('peyton@omniaura.ai')
    const body = JSON.parse(String(init.body))
    expect(body.settings.expected_team_id).toBe('HS4W876DT9')
    expect(body.settings.require_strict_mdm).toBe(true)
  })
})
