import { afterEach, expect, it, vi } from 'vitest'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import {
  BACKROOM_READ_SCOPE,
  TOOL_SCOPE_REQUIREMENTS,
  createBackroomMcpServer,
} from './mcp.server'
import { fetchDittoAccountLinks } from './ditto-account-links.service'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

const sampleLinksResponse = {
  config: {
    enabled: true,
    issuer: 'https://ditto.example.test',
    redirect_url: 'https://dittobench.ai/api/v1/miner-auth/ditto/callback',
    return_url: 'https://dittobench.ai/#/reviews',
    allow_spend_scope: true,
    client_id_configured: true,
    client_secret_configured: true,
    callback_challenge_configured: false,
  },
  counts: {
    miner_hotkey_links_active: 2,
    coldkey_links_active: 1,
    credits_spend_enabled_count: 2,
    pending_attempts: 1,
  },
  limit: 25,
  miner_ditto_links: [
    {
      miner_hotkey: '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY',
      ditto_user_id: 'ditto-user-1',
      granted_scopes: ['openid', 'email', 'credits:spend'],
      credits_spend_enabled: true,
      bound_coldkey: '5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty',
      linked_via: 'cli',
      linked_at: '2026-12-01T12:00:00Z',
      updated_at: '2026-12-01T12:05:00Z',
    },
  ],
  coldkey_ditto_links: [
    {
      miner_coldkey: '5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty',
      ditto_user_id: 'ditto-user-1',
      granted_scopes: ['openid', 'email'],
      credits_spend_enabled: false,
      linked_via: 'dashboard',
      linked_at: '2026-12-01T11:00:00Z',
      updated_at: '2026-12-01T11:00:00Z',
    },
  ],
  miner_ditto_links_truncated: false,
  coldkey_ditto_links_truncated: false,
}

it('serves get_ditto_account_links under backroom:read and strips unexpected secrets/PII', async () => {
  vi.stubEnv('DITTO_ADMIN_API_TOKEN', 'synthetic-ditto-links-token')
  vi.stubEnv('DITTO_PLATFORM_API_BASE_URL', 'https://platform.example.test')
  const mock = vi.fn().mockResolvedValue(
    Response.json({
      ...sampleLinksResponse,
      config: {
        ...sampleLinksResponse.config,
        client_secret: 'SHOULD_BE_STRIPPED_SECRET',
        callback_challenge_token: 'SHOULD_BE_STRIPPED_CHALLENGE',
      },
      miner_ditto_links: [
        {
          ...sampleLinksResponse.miner_ditto_links[0],
          ditto_email: 'private@example.test',
        },
      ],
    }),
  )
  vi.stubGlobal('fetch', mock)
  const server = createBackroomMcpServer({
    session: {
      version: 2,
      uid: 'reader',
      email: 'reader@omniaura.ai',
      name: 'Reader',
      picture: '',
      accessLevel: 'read',
      issuedAt: Date.now(),
      expiresAt: Date.now() + 60_000,
    },
    scopes: [BACKROOM_READ_SCOPE],
    clientName: 'Ditto account links test',
  })
  const client = new Client({ name: 'ditto-links-test', version: '1' })
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair()
  await Promise.all([
    server.connect(serverTransport),
    client.connect(clientTransport),
  ])
  try {
    expect(TOOL_SCOPE_REQUIREMENTS.get('get_ditto_account_links')).toBe(
      BACKROOM_READ_SCOPE,
    )
    const result = await client.callTool({
      name: 'get_ditto_account_links',
      arguments: {
        hotkey: '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY',
        dittoUserId: 'ditto-user-1',
        limit: 10,
      },
    })
    expect(result.isError).not.toBe(true)
    const text = JSON.stringify(result)
    expect(text).not.toContain('SHOULD_BE_STRIPPED')
    expect(text).not.toContain('private@example.test')
    expect(mock.mock.calls[0][0]).toContain(
      '/api/v1/admin/ditto-account-links?hotkey=5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY&ditto_user_id=ditto-user-1&limit=10',
    )
    expect(mock.mock.calls[0][1].method).toBe('GET')
  } finally {
    await client.close()
    await server.close()
  }
})

it('validates filter bounds before calling Platform', async () => {
  const mock = vi.fn()
  vi.stubGlobal('fetch', mock)
  await expect(fetchDittoAccountLinks({ limit: 0 })).rejects.toThrow()
  await expect(fetchDittoAccountLinks({ limit: 101 })).rejects.toThrow()
  await expect(fetchDittoAccountLinks({ hotkey: '   ' })).rejects.toThrow()
  expect(mock).not.toHaveBeenCalled()
})
