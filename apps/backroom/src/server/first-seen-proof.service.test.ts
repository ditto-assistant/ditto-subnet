import { afterEach, expect, it, vi } from 'vitest'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import {
  BACKROOM_READ_SCOPE,
  TOOL_SCOPE_REQUIREMENTS,
  createBackroomMcpServer,
} from './mcp.server'
import { fetchFirstSeenProof } from './first-seen-proof.service'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

const artifactId = '11111111-1111-4111-8111-111111111111'
const sampleProofResponse = {
  enabled: true,
  authority_enabled: false,
  chain_anchor_enabled: false,
  query_kind: 'artifact_id',
  query_value: artifactId,
  lane: 'agent',
  signer_public_keys: ['a'.repeat(64)],
  first_seen: {
    leaf: {
      schema_version: 1,
      seq: 1,
      artifact_id: artifactId,
      lane: 'agent',
      source_sha256: 'b'.repeat(64),
      tree_sha256: 'c'.repeat(64),
      owner_commitment: 'd'.repeat(64),
      uploaded_at: '2026-12-01T12:00:00Z',
      prev_entry_hash: '0'.repeat(64),
      entry_hash: 'e'.repeat(64),
      leaf_hash: 'f'.repeat(64),
      signer_key_id: '1'.repeat(64),
      entry_signature: '2'.repeat(128),
      backfilled: false,
    },
    checkpoint: {
      schema_version: 1,
      checkpoint_id: 1,
      tree_size: 2,
      first_seq: 1,
      last_seq: 2,
      head_entry_hash: '3'.repeat(64),
      merkle_root: '4'.repeat(64),
      prev_checkpoint_hash: '0'.repeat(64),
      checkpoint_hash: '5'.repeat(64),
      published_at: '2026-12-01T12:05:00Z',
      signer_key_id: '1'.repeat(64),
      signature: '6'.repeat(128),
      chain_anchor_tx: null,
    },
    leaf_index: 0,
    audit_path: [{ hash: '7'.repeat(64), side: 'right' }],
    checkpoint_pending: false,
    verified: true,
  },
  matches: [],
  total_matches: 1,
}

it('serves get_first_seen_proof under backroom:read and strips unexpected private fields', async () => {
  vi.stubEnv('DITTO_ADMIN_API_TOKEN', 'synthetic-first-seen-token')
  vi.stubEnv('DITTO_PLATFORM_API_BASE_URL', 'https://platform.example.test')
  const mock = vi.fn().mockResolvedValue(
    Response.json({
      ...sampleProofResponse,
      raw_coldkey: '5ShouldBeStrippedColdkey',
      first_seen: {
        ...sampleProofResponse.first_seen,
        leaf: {
          ...sampleProofResponse.first_seen.leaf,
          miner_hotkey: '5ShouldBeStrippedHotkey',
        },
      },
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
    clientName: 'First-seen proof test',
  })
  const client = new Client({ name: 'first-seen-test', version: '1' })
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair()
  await Promise.all([
    server.connect(serverTransport),
    client.connect(clientTransport),
  ])
  try {
    expect(TOOL_SCOPE_REQUIREMENTS.get('get_first_seen_proof')).toBe(
      BACKROOM_READ_SCOPE,
    )
    const result = await client.callTool({
      name: 'get_first_seen_proof',
      arguments: { artifactId, lane: 'agent', checkpointId: 1 },
    })
    expect(result.isError).not.toBe(true)
    const text = JSON.stringify(result)
    expect(text).not.toContain('ShouldBeStripped')
    expect(mock.mock.calls[0][0]).toContain(
      `/api/v1/admin/first-seen/proof?artifact_id=${artifactId}&lane=agent&checkpoint_id=1`,
    )
    expect(mock.mock.calls[0][1].method).toBe('GET')
  } finally {
    await client.close()
    await server.close()
  }
})

it('rejects missing, ambiguous, or malformed selectors before calling Platform', async () => {
  const mock = vi.fn()
  vi.stubGlobal('fetch', mock)
  await expect(fetchFirstSeenProof({})).rejects.toThrow()
  await expect(
    fetchFirstSeenProof({ artifactId, sourceSha256: 'a'.repeat(64) }),
  ).rejects.toThrow()
  await expect(
    fetchFirstSeenProof({ sourceSha256: '../secret' }),
  ).rejects.toThrow()
  expect(mock).not.toHaveBeenCalled()
})
