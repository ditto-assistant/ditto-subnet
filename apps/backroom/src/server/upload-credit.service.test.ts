import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BACKROOM_READ_SCOPE, BACKROOM_WRITE_SCOPE } from './mcp-contract.server'

vi.mock('./auth.functions', () => ({
  authMiddleware: {},
  writeAuthMiddleware: {},
  sameOriginMiddleware: {},
}))
vi.mock('@tanstack/react-start/server-only', () => ({}))
vi.mock('@tanstack/react-start/server', () => ({ setResponseHeader: vi.fn() }))

const ID = '11111111-2222-4333-8444-555555555555'
const SHA = 'ab'.repeat(32)
const REASON = 'The upload never reached a validator.'
const GRANT = {
  original_agent_id: ID, original_agent_name: 'old-agent',
  miner_hotkey: '5Hotkey', miner_coldkey: '5Coldkey', original_amount_rao: 40_000_000,
  reason: REASON, granted_by: 'operator@heyditto.ai', operator_proof: 'verified',
  granted_at: '2026-12-27T12:00:00Z', state: 'unspent', expires_at: '2027-03-27T12:00:00Z',
  spent_agent_id: null,
  upload_flags: `--payment-block-hash 0x${'1'.repeat(64)} --payment-block-number 1 --payment-extrinsic-index 0`,
}
const PREVIEW = {
  original_agent_id: ID, original_agent_name: 'old-agent', agent_status: 'evaluating', score_count: 0,
  submitted_at: '2026-08-16T12:00:00Z', artifact_sha256: SHA, miner_hotkey: '5Hotkey',
  miner_coldkey: '5Coldkey', original_amount_rao: 40_000_000, can_grant: true, refusal: null,
  confirmation: `CREDIT ${ID}`, expires_after_days: 90, grant: null, generated_at: '2026-12-27T12:00:00Z',
}

async function connect(scopes: string[]) {
  const { createBackroomMcpServer } = await import('./mcp.server')
  const server = createBackroomMcpServer({
    session: { email: 'Operator@heyditto.ai', name: 'Operator', accessLevel: 'write', issuedAt: 0, expiresAt: 4_000_000_000 },
    scopes, clientName: 'Test client',
  } as never)
  const client = new Client({ name: 'upload-credit-test', version: '1.0.0' })
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair()
  await Promise.all([server.connect(serverTransport), client.connect(clientTransport)])
  return { client, server }
}

describe('upload credits', () => {
  beforeEach(() => {
    vi.stubEnv('DITTO_PLATFORM_API_BASE_URL', 'https://platform.example.test')
    vi.stubEnv('DITTO_ADMIN_API_TOKEN', 'synthetic-upload-credit-token')
    vi.stubEnv('BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET', 'synthetic-credit-proof-secret-for-tests')
  })
  afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs() })

  it('previews one upload and lists every grant', async () => {
    const mock = vi.fn()
      .mockResolvedValueOnce(Response.json(PREVIEW))
      .mockResolvedValueOnce(Response.json({ grants: [GRANT], generated_at: '2026-12-27T12:00:00Z' }))
    vi.stubGlobal('fetch', mock)
    const { client, server } = await connect([BACKROOM_READ_SCOPE])

    const preview = await client.callTool({ name: 'get_upload_credits', arguments: { agentId: ID.toUpperCase() } })
    const list = await client.callTool({ name: 'get_upload_credits', arguments: {} })

    expect(preview.isError).not.toBe(true)
    expect(list.isError).not.toBe(true)
    const urls = mock.mock.calls.map(([url]) => { const u = new URL(String(url)); return u.pathname + u.search })
    expect(urls).toEqual([
      `/api/v1/admin/upload-credits/${ID}`,
      '/api/v1/admin/upload-credits?limit=50&offset=0',
    ])
    await client.close(); await server.close()
  })

  it('grants as the signed-in operator, with the operator proof', async () => {
    const mock = vi.fn().mockResolvedValue(Response.json(GRANT))
    vi.stubGlobal('fetch', mock)
    const { client, server } = await connect([BACKROOM_READ_SCOPE, BACKROOM_WRITE_SCOPE])
    const args = { agentId: ID, expectedSha256: SHA, reason: REASON, confirmation: `CREDIT ${ID}` }

    for (const bad of [{ confirmation: 'CREDIT' }, { reason: 'short' }, { expectedSha256: 'ab' }]) {
      const refused = await client.callTool({ name: 'grant_upload_credit', arguments: { ...args, ...bad } })
      expect(refused.isError).toBe(true)
    }
    expect(mock).not.toHaveBeenCalled()

    const granted = await client.callTool({ name: 'grant_upload_credit', arguments: args })
    expect(granted.isError).not.toBe(true)
    const [url, init] = mock.mock.calls[0]
    expect(new URL(String(url)).pathname).toBe(`/api/v1/admin/upload-credits/${ID}`)
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('X-Backroom-Operator-Proof')).toMatch(/^\d{10}:[0-9a-f]{64}$/)
    expect(JSON.parse(init.body)).toMatchObject({
      reason: REASON, expected_sha256: SHA, confirmation: `CREDIT ${ID}`,
    })
    await client.close(); await server.close()
  })

  it('needs write access to grant', async () => {
    const mock = vi.fn()
    vi.stubGlobal('fetch', mock)
    const { client, server } = await connect([BACKROOM_READ_SCOPE])
    const refused = await client.callTool({
      name: 'grant_upload_credit',
      arguments: { agentId: ID, expectedSha256: SHA, reason: REASON, confirmation: `CREDIT ${ID}` },
    })
    expect(refused.isError).toBe(true)
    expect(mock).not.toHaveBeenCalled()
    await client.close(); await server.close()
  })
})
