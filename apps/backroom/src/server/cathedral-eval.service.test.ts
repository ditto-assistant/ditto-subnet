import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  BACKROOM_READ_SCOPE,
  BACKROOM_WRITE_SCOPE,
  createBackroomMcpServer,
  type McpGrantProps,
} from './mcp.server'

const session = {
  version: 2 as const,
  uid: 'staff-1',
  email: 'staff@omniaura.ai',
  name: 'Staff User',
  picture: '',
  accessLevel: 'write' as const,
  issuedAt: Date.now(),
  expiresAt: Date.now() + 7 * 24 * 60 * 60_000,
}

const original = process.env.DITTO_ADMIN_API_TOKEN
const AGENT_ID = '11111111-1111-4111-8111-111111111111'
const BUNDLE_SHA = 'a'.repeat(64)

async function connect(scopes: Array<string>) {
  const props: McpGrantProps = { session, scopes, clientName: 'Test client' }
  const server = createBackroomMcpServer(props)
  const client = new Client({ name: 'cathedral-eval-test', version: '1.0.0' })
  const [a, b] = InMemoryTransport.createLinkedPair()
  await Promise.all([server.connect(b), client.connect(a)])
  return { client, server }
}

function json(response: unknown): Record<string, unknown> {
  const content = (response as { content: Array<{ type: string; text: string }> }).content
  return JSON.parse(content[0].text) as Record<string, unknown>
}

const settingsValues = {
  mode: 'shadow' as const,
  canary_agent_ids: [],
  max_concurrent_rooms: 2,
  dedicated_hotel_id: null,
  validator_fallback: true,
  fallback_after_minutes: 60,
  score_diff_z: 1.64,
  runner_policy: { version: 1 },
  shadow_sample_per_hour: 4,
  replicates_per_agent: 3,
}

const settingsView = {
  settings: settingsValues,
  defaults: { ...settingsValues, mode: 'off', runner_policy: null },
  version: 1,
  updated_by: 'ops@omniaura.ai',
  updated_at: '2026-12-15T12:00:00Z',
  runner_policy_digest: 'b'.repeat(64),
  room_command_sha256: 'c'.repeat(64),
  confirmation_hint: 'APPLY CATHEDRAL EVAL SHADOW',
}

const attestationRow = {
  id: 1,
  lease_id: 'lease-1',
  agent_id: AGENT_ID,
  bench_version: 19,
  purpose: 'shadow',
  bundle_sha256: BUNDLE_SHA,
  platform_verdict: 'verified',
  rejection_code: null,
  detail: null,
  verifier_package_version: '0.1.0',
  composite: 0.72,
  composite_stderr: 0.02,
  cost_usd: 1.25,
  wall_ms: 42_000,
  hotel: 'hotel-1',
  measurement: 'd'.repeat(96),
  tenancy: 'dedicated',
  validator_verified: 3,
  validator_rejected: 0,
  created_at: '2026-12-15T12:10:00Z',
}

const responses: Record<string, unknown> = {
  '/api/v1/admin/cathedral-eval/settings': settingsView,
  '/api/v1/admin/cathedral-eval/settings/audit?limit=10&offset=0': {
    items: [
      {
        id: 1,
        version: 1,
        actor: 'ops@omniaura.ai',
        reason: 'enable shadow comparison',
        before: { mode: 'off' },
        after: { mode: 'shadow' },
        created_at: '2026-12-15T12:00:00Z',
      },
    ],
    count: 1,
    limit: 10,
    offset: 0,
  },
  [`/api/v1/admin/cathedral-eval/attestations?limit=25&offset=0&status=verified&agent_id=${AGENT_ID}`]: {
    items: [attestationRow],
    count: 1,
    limit: 25,
    offset: 0,
  },
  [`/api/v1/admin/cathedral-eval/attestations/${BUNDLE_SHA}`]: {
    attestation: attestationRow,
    lease: { lease_id: 'lease-1' },
    runner_policy: { version: 1 },
    statement: { composite: 0.72 },
    validator_verdicts: [
      {
        validator_hotkey: '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY',
        verdict: 'verified',
        code: null,
        protocol: 38,
        reported_at: '2026-12-15T12:11:00Z',
      },
    ],
    bundle_bytes: 2048,
  },
  '/api/v1/admin/cathedral-eval/shadow-diffs?limit=50&offset=0': {
    summary: {
      n_agents: 1,
      n_within: 1,
      pct_within: 1,
      mean_diff: 0.01,
      mean_diff_ci95: [-0.02, 0.04],
      verifier_disagreements: 0,
      score_diff_z: 1.64,
    },
    rows: [
      {
        agent_id: AGENT_ID,
        bench_version: 19,
        cathedral_composite: 0.72,
        cathedral_stderr: 0.02,
        validator_median_composite: 0.71,
        validator_stderr: 0.02,
        validator_scores: 3,
        diff: 0.01,
        z: 0.35,
        within: true,
      },
    ],
    count: 1,
    limit: 50,
    offset: 0,
  },
  '/api/v1/admin/cathedral-eval/verifier-fleet': {
    required_protocol: 38,
    required_mode: 'enforce',
    live_validators: 2,
    live_supporting: 2,
    live_enforcing: 1,
    fleet_ready: false,
    rows: [
      {
        validator_hotkey: '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY',
        verified: 4,
        rejected: 0,
        disagreements: 0,
        last_reported_at: '2026-12-15T12:11:00Z',
        last_report_protocol: 38,
        heartbeat_protocol: 38,
        heartbeat_seen_at: '2026-12-15T12:12:00Z',
        verifier_mode: 'enforce',
        supports_verifier: true,
        cutover_ready: true,
      },
    ],
  },
  '/api/v1/admin/cathedral-eval/leases?limit=50&offset=0&status=verified': {
    items: [
      {
        lease_id: 'lease-1',
        agent_id: AGENT_ID,
        miner_hotkey: '5Fminer',
        bench_version: 19,
        seed: 42,
        replicate: 1,
        purpose: 'shadow',
        status: 'verified',
        weight_eligible: false,
        worker_id: 'worker-1',
        dueling_season_id: null,
        issued_at: 1_765_800_000,
        deadline: 1_765_803_600,
        failure_code: null,
        failure_detail: null,
        created_at: '2026-12-15T12:00:00Z',
        finished_at: '2026-12-15T12:10:00Z',
      },
    ],
    count: 1,
    limit: 50,
    offset: 0,
  },
}

afterEach(() => {
  vi.unstubAllGlobals()
  if (original === undefined) delete process.env.DITTO_ADMIN_API_TOKEN
  else process.env.DITTO_ADMIN_API_TOKEN = original
})

describe('Cathedral eval Backroom MCP tools', () => {
  it('routes all read tools to the Platform admin endpoints', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    const fetchMock = vi.fn(async (input: string | URL) => {
      const url = new URL(typeof input === 'string' ? input : input.toString())
      const key = `${url.pathname}${url.search}`
      expect(responses).toHaveProperty(key)
      return new Response(JSON.stringify(responses[key]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    const { client } = await connect([BACKROOM_READ_SCOPE])

    const settingsRes = json(
      await client.callTool({ name: 'get_cathedral_eval_settings', arguments: { auditLimit: 10 } }),
    )
    expect(settingsRes.version).toBe(1)
    expect(settingsRes.audit_count).toBe(1)

    const listRes = json(
      await client.callTool({
        name: 'list_cathedral_eval_attestations',
        arguments: { status: 'verified', agentId: AGENT_ID, limit: 25 },
      }),
    )
    expect(listRes.count).toBe(1)

    const oneRes = json(
      await client.callTool({
        name: 'get_cathedral_eval_attestation',
        arguments: { bundleSha256: BUNDLE_SHA },
      }),
    )
    expect(oneRes.bundle_bytes).toBe(2048)

    const diffsRes = json(
      await client.callTool({ name: 'get_cathedral_shadow_diffs', arguments: {} }),
    )
    expect((diffsRes.summary as { n_agents: number }).n_agents).toBe(1)

    const fleetRes = json(
      await client.callTool({ name: 'get_cathedral_verifier_fleet', arguments: {} }),
    )
    expect(fleetRes.required_mode).toBe('enforce')
    expect(fleetRes.live_enforcing).toBe(1)
    expect(fleetRes.fleet_ready).toBe(false)

    const leasesRes = json(
      await client.callTool({
        name: 'list_cathedral_eval_leases',
        arguments: { status: 'verified' },
      }),
    )
    expect(leasesRes.count).toBe(1)
  })

  it('merges partial settings updates and forwards actor/version/reason', async () => {
    process.env.DITTO_ADMIN_API_TOKEN = 'test-token'
    let capturedBody: Record<string, unknown> | null = null
    const fetchMock = vi.fn(async (input: string | URL, init?: RequestInit) => {
      const url = new URL(typeof input === 'string' ? input : input.toString())
      if (init?.method === 'PUT' && url.pathname === '/api/v1/admin/cathedral-eval/settings') {
        capturedBody = JSON.parse(String(init.body)) as Record<string, unknown>
        return new Response(
          JSON.stringify({
            ...settingsView,
            version: 2,
            settings: { ...settingsValues, max_concurrent_rooms: 4 },
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify(settingsView), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    const { client } = await connect([BACKROOM_READ_SCOPE, BACKROOM_WRITE_SCOPE])
    const res = json(
      await client.callTool({
        name: 'set_cathedral_eval_settings',
        arguments: {
          expectedVersion: 1,
          settings: { max_concurrent_rooms: 4 },
          reason: 'increase concurrency for shadow sample',
          confirmation: 'APPLY CATHEDRAL EVAL SHADOW',
        },
      }),
    )
    expect(res.version).toBe(2)
    expect(capturedBody).toMatchObject({
      expected_version: 1,
      actor: 'staff@omniaura.ai',
      reason: 'increase concurrency for shadow sample',
      confirmation: 'APPLY CATHEDRAL EVAL SHADOW',
      settings: {
        ...settingsValues,
        max_concurrent_rooms: 4,
      },
    })
  })
})
