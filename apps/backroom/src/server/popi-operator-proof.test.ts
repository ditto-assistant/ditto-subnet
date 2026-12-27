import { createHash, createHmac } from 'node:crypto'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BACKROOM_READ_SCOPE, BACKROOM_WRITE_SCOPE } from './mcp-contract.server'

const OPERATOR = 'Operator@heyditto.ai'
const SECRET = 'synthetic-popi-proof-secret-for-unit-tests'

vi.mock('./auth.functions', () => ({
  authMiddleware: {},
  writeAuthMiddleware: {},
  sameOriginMiddleware: {},
}))
vi.mock('@tanstack/react-start/server', () => ({ setResponseHeader: vi.fn() }))
// Run each page's server function as the signed-in operator.
vi.mock('@tanstack/react-start', async (original) => ({
  ...(await original<object>()),
  createServerFn: () => {
    let schema: { parse: (data: unknown) => unknown } | undefined
    const builder = {
      middleware: () => builder,
      validator: (next: typeof schema) => {
        schema = next
        return builder
      },
      handler: (run: (input: unknown) => unknown) => async (input?: { data: unknown }) =>
        run({
          context: { session: { email: OPERATOR } },
          data: schema ? schema.parse(input?.data) : undefined,
        }),
    }
    return builder
  },
}))

const ID = '11111111-2222-4333-8444-555555555555'
const RECEIPT = {
  track: 'agent',
  miner_coldkey: 'ck',
  miner_hotkey: 'hk',
  submission_id: 'sub-1',
  source_sha256: 'b'.repeat(64),
  feature_slug: 'feature-one',
  feature_title: 'Feature one',
  feature_summary: 'Links records by time.',
  impact_tier: 'T2',
  council_verdict: { consensus: 'human_override' },
  confirmation: 'MINT POPI RECEIPT feature-one',
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.stubEnv('DITTO_ADMIN_API_TOKEN', 'secret')
  vi.stubEnv('BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET', SECRET)
  fetchMock = vi.fn(async () => Response.json({ receipt_id: ID }))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

function lastRequest() {
  const [url, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit]
  return {
    path: new URL(url).pathname,
    method: init.method,
    body: String(init.body ?? ''),
    headers: init.headers as Record<string, string>,
  }
}

/** Check the proof the way Platform does. */
function expectSigned(path: string) {
  const sent = lastRequest()
  expect(sent.path).toBe(path)
  const [timestamp, signature] = sent.headers['X-Backroom-Operator-Proof']!.split(':')
  const digest = createHash('sha256').update(sent.body).digest('hex')
  const message = [timestamp, OPERATOR.toLowerCase(), sent.method, path, digest].join('\n')
  expect(signature).toBe(createHmac('sha256', SECRET).update(message).digest('hex'))
}

async function connect() {
  const { createBackroomMcpServer } = await import('./mcp.server')
  const now = Math.floor(Date.now() / 1000)
  const server = createBackroomMcpServer({
    session: {
      email: OPERATOR,
      name: 'Operator',
      accessLevel: 'write',
      issuedAt: now,
      expiresAt: now + 600,
    },
    scopes: [BACKROOM_READ_SCOPE, BACKROOM_WRITE_SCOPE],
    clientName: 'Test client',
  } as Parameters<typeof createBackroomMcpServer>[0])
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair()
  const client = new Client({ name: 'test', version: '1' })
  await Promise.all([server.connect(serverSide), client.connect(clientSide)])
  return client
}

describe('PoPI writes carry the signed-in operator', () => {
  it.each([
    ['mint_popi_receipt', RECEIPT, '/receipts'],
    [
      'update_popi_receipt',
      {
        receiptId: ID,
        expectedVersion: 1,
        blog_post_url: null,
        reason: 'The write-up moved',
        confirmation: `UPDATE POPI RECEIPT ${ID}`,
      },
      `/receipts/${ID}/update`,
    ],
    [
      'revoke_popi_receipt',
      {
        receiptId: ID,
        reason: 'Credited to the wrong miner',
        confirmation: `REVOKE POPI RECEIPT ${ID}`,
      },
      `/receipts/${ID}/revoke`,
    ],
    [
      'decide_popi_reward',
      {
        evaluationId: ID,
        action: 'decline',
        featureSlug: 'feature-one',
        publicReason: 'Too little room for a clear gain',
        reason: 'Owner decided after the trial',
        confirmation: `DECLINE POPI REWARD ${ID} feature-one`,
      },
      `/evaluations/${ID}/reward-decision`,
    ],
    [
      'upsert_popi_capability',
      {
        slug: 'feature-one',
        title: 'Feature one',
        summary: 'Summary.',
        blog_post_url: 'https://heyditto.ai/blog/feature-one',
        track: 'agent',
        shipped_at: '2026-12-01T00:00:00Z',
      },
      '/capabilities',
    ],
  ])('from the MCP tool %s', async (name, args, path) => {
    const client = await connect()
    const response = await client.callTool({ name, arguments: args })
    expect(response.isError, JSON.stringify(response.content)).not.toBe(true)
    expectSigned(`/api/v1/admin/popi${path}`)
    await client.close()
  })

  it('on a status read, as a check that changes nothing', async () => {
    const { fetchPopiStatus } = await import('./popi.service')
    await fetchPopiStatus(OPERATOR).catch(() => undefined)
    expect(lastRequest().method).toBe('GET')
    expectSigned('/api/v1/admin/popi/status')
  })

  it('from the Ready to reward page', async () => {
    const { mintPopiReceipt } = await import('./admin.functions')
    await mintPopiReceipt({ data: RECEIPT as never })
    expectSigned('/api/v1/admin/popi/receipts')
  })

  it('still writes, unsigned, while the proof secret is not installed', async () => {
    vi.stubEnv('BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET', '')
    const { mintPopiReceipt } = await import('./popi.service')
    await mintPopiReceipt(RECEIPT, OPERATOR)
    expect(lastRequest().headers).not.toHaveProperty('X-Backroom-Operator-Proof')
  })
})
