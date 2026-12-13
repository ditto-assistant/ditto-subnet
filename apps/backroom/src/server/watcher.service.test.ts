import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BACKROOM_READ_SCOPE, createBackroomMcpServer, type McpGrantProps } from './mcp.server'
import {
  TELEMETRY_APPEND_TOOL_NAMES, TOOL_SCOPE_REQUIREMENTS, WRITE_TOOL_NAMES,
} from './mcp-contract.server'
import { sameWatcherEvent } from './watcher.service'

const session = {
  version: 2 as const,
  uid: 'staff-1',
  email: 'staff@omniaura.ai',
  name: 'Staff User',
  picture: '',
  accessLevel: 'read' as const,
  issuedAt: Date.now(),
  expiresAt: Date.parse('2026-12-17T12:00:00Z'),
}

const original = process.env.DITTO_ADMIN_API_TOKEN
const MINER = '5FKbkmKbJHTgsELVPigLJqbmovaviDN7dHZzX7UJ6xoqG4fx'
const OTHER = '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY'
const AUTHOR = '5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw'
const AGENT_NEW = '11111111-1111-4111-8111-111111111111'
const AGENT_OLD = '22222222-2222-4222-8222-222222222222'
const EVENT_ID = '33333333-3333-4333-8333-333333333333'
const WATCHER_TOOLS = [
  'get_miner_status_brief', 'prepare_miner_reply', 'prepare_github_issue',
  'prepare_pr_review_request', 'record_watcher_event', 'list_watcher_events',
]

async function connect(scopes: Array<string> = [BACKROOM_READ_SCOPE]) {
  const props: McpGrantProps = { session, scopes, clientName: 'Ditto Code' }
  const server = createBackroomMcpServer(props)
  const client = new Client({ name: 'watcher-test', version: '1.0.0' })
  const [a, b] = InMemoryTransport.createLinkedPair()
  await Promise.all([server.connect(b), client.connect(a)])
  return { client, server }
}

function json(response: unknown): Record<string, any> {
  const content = (response as { content: Array<{ type: string; text: string }> }).content
  return JSON.parse(content[0].text) as Record<string, any>
}

function link(hotkey: string, githubUserId: number, login: string) {
  return {
    link_id: `00000000-0000-4000-8000-${String(githubUserId).padStart(12, '0')}`,
    netuid: 118, hotkey, coldkey: OTHER, github_user_id: githubUserId, github_login: login,
    link_attempt_id: '55555555-5555-4555-8555-555555555555', key_kind: 'hotkey', signer: hotkey,
    signature: 'a'.repeat(128), nonce: '66666666-6666-4666-8666-666666666666',
    issued_at: '2026-12-01T00:00:00Z', linked_at: '2026-12-01T00:00:00Z', revoked_at: null,
    owner_block: 1, owner_block_hash: '0xabc',
  }
}

const watcherEvent = {
  seq: 7, event_id: EVENT_ID, run_id: 'watch-1', kind: 'issue_filed', summary: 'Filed #4100',
  agent_id: null, hotkey: null, github_repo: 'ditto-assistant/ditto-subnet', pr_number: null,
  issue_number: 4100, job_id: null, external_url: 'https://github.com/ditto-assistant/ditto-subnet/issues/4100',
  dedupe_key: 'stuck:1', details: {}, actor: 'staff@omniaura.ai', client_name: 'Ditto Code',
  occurred_at: null, recorded_at: '2026-12-10T12:00:00Z', redacted_at: null,
}

type Call = { method: string; path: string; query: URLSearchParams; body: unknown; actor: string | null }

function stubPlatform(routes: Record<string, (call: Call) => [number, unknown]>) {
  process.env.DITTO_ADMIN_API_TOKEN = 'synthetic-token'
  const calls: Call[] = []
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const parsed = new URL(url)
    const headers = new Headers(init?.headers)
    const call: Call = {
      method: init?.method ?? 'GET',
      path: parsed.pathname,
      query: parsed.searchParams,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
      actor: headers.get('X-Admin-Actor'),
    }
    calls.push(call)
    const route = routes[`${call.method} ${call.path}`]
    const [status, payload] = route ? route(call) : [404, { detail: 'not found' }]
    return Response.json(payload, { status })
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
}

const profileRoutes = {
  [`GET /api/v1/public/miners/${MINER}`]: (): [number, unknown] => [200, {
    miner_hotkey: MINER,
    submissions: [
      { agent_id: AGENT_OLD, name: 'old', version: 1, status: 'scored', created_at: '2026-12-01T00:00:00Z' },
      { agent_id: AGENT_NEW, name: 'new', version: 2, status: 'under_review', created_at: '2026-12-09T00:00:00Z' },
    ],
  }],
  [`GET /api/v1/public/agent/${AGENT_NEW}/summary`]: (): [number, unknown] => [200, {
    agent_id: AGENT_NEW, miner_hotkey: MINER, status: 'under_review', score_count: 2, quorum: 3,
    review_conclusion: 'pending', avatar_url: '/api/v1/public/miners/x/avatar',
  }],
  [`GET /api/v1/public/agent/${AGENT_OLD}/summary`]: (): [number, unknown] => [200, {
    agent_id: AGENT_OLD, miner_hotkey: MINER, status: 'scored', score_count: 3, quorum: 3,
  }],
}

describe('subnet-watcher tools', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    if (original === undefined) delete process.env.DITTO_ADMIN_API_TOKEN
    else process.env.DITTO_ADMIN_API_TOKEN = original
  })

  it('publishes read-only helpers and one read-scope telemetry append', async () => {
    const { client, server } = await connect()
    try {
      const tools = new Map((await client.listTools()).tools.map((tool) => [tool.name, tool]))
      for (const name of WATCHER_TOOLS.filter((name) => name !== 'record_watcher_event')) {
        expect(tools.get(name)?.annotations?.readOnlyHint, name).toBe(true)
        expect(WRITE_TOOL_NAMES.has(name), name).toBe(false)
      }
      expect(tools.get('record_watcher_event')?.annotations).toMatchObject({
        readOnlyHint: false, destructiveHint: false, idempotentHint: true,
      })
      expect([...TELEMETRY_APPEND_TOOL_NAMES]).toEqual(['record_watcher_event'])
      expect(WRITE_TOOL_NAMES.has('record_watcher_event')).toBe(false)
      expect(TOOL_SCOPE_REQUIREMENTS.get('record_watcher_event')).toBe(BACKROOM_READ_SCOPE)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('reports the operator session deadline unattended clients must re-authorize by', async () => {
    const { client, server } = await connect()
    try {
      const access = json(await client.callTool({ name: 'get_backroom_access', arguments: {} }))
      expect(access.session_expires_at).toBe('2026-12-17T12:00:00.000Z')
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('records a watcher event on a read-only grant with the operator as actor', async () => {
    const calls = stubPlatform({
      'POST /api/v1/admin/watcher-events': (call) => [200, {
        created: true,
        event: { ...watcherEvent, event_id: (call.body as { event_id: string }).event_id },
      }],
    })
    const { client, server } = await connect()
    try {
      const response = await client.callTool({
        name: 'record_watcher_event',
        arguments: {
          runId: 'watch-1', kind: 'issue_filed', summary: 'Filed #4100', githubRepo: 'ditto-assistant/ditto-subnet',
          issueNumber: 4100, externalUrl: 'https://github.com/ditto-assistant/ditto-subnet/issues/4100', dedupeKey: 'stuck:1',
        },
      })
      expect(response.isError).not.toBe(true)
      const payload = json(response)
      expect(payload).toMatchObject({ created: true, self_reported: true })
      expect(calls).toHaveLength(1)
      expect(calls[0]).toMatchObject({ method: 'POST', path: '/api/v1/admin/watcher-events', actor: 'staff@omniaura.ai' })
      expect(calls[0]!.body).toMatchObject({
        run_id: 'watch-1', kind: 'issue_filed', issue_number: 4100, dedupe_key: 'stuck:1',
        client_name: 'Ditto Code', details: {},
      })
      expect((calls[0]!.body as { event_id: string }).event_id).toMatch(/^[0-9a-f-]{36}$/)
      expect(payload.event.event_id).toBe((calls[0]!.body as { event_id: string }).event_id)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('settles an uncertain append by reading the exact event back', async () => {
    const stored = { ...watcherEvent, kind: 'decision', summary: 'Skip: already filed', issue_number: null,
      github_repo: null, external_url: null, details: { b: 2, a: 1 } }
    const arguments_ = { eventId: EVENT_ID, runId: 'watch-1', kind: 'decision', summary: 'Skip: already filed',
      dedupeKey: 'stuck:1', details: { a: 1, b: 2 } }
    stubPlatform({
      'POST /api/v1/admin/watcher-events': () => [502, { detail: 'bad gateway' }],
      'GET /api/v1/admin/watcher-events': (call) => {
        expect(call.query.get('event_id')).toBe(EVENT_ID)
        return [200, { total: 1, limit: 1, offset: 0, has_more: false, counts_by_kind: {}, events: [stored], self_reported: true }]
      },
    })
    const { client, server } = await connect()
    try {
      const applied = await client.callTool({ name: 'record_watcher_event', arguments: arguments_ })
      expect(applied.isError).not.toBe(true)
      expect(json(applied)).toMatchObject({ created: false, event: { event_id: EVENT_ID } })

      // The same id holding a different payload is a conflict, not this write.
      stubPlatform({
        'POST /api/v1/admin/watcher-events': () => [409, { detail: 'event_id was already recorded with different content' }],
        'GET /api/v1/admin/watcher-events': () => [200, {
          total: 1, limit: 1, offset: 0, has_more: false, counts_by_kind: {},
          events: [{ ...stored, details: { a: 1, b: 3 } }], self_reported: true,
        }],
      })
      const conflict = await client.callTool({ name: 'record_watcher_event', arguments: arguments_ })
      expect(conflict.isError).toBe(true)

      // The same id recorded by another actor is also a conflict, never settled as applied.
      stubPlatform({
        'POST /api/v1/admin/watcher-events': () => [409, { detail: 'event_id was already recorded with different content or actor' }],
        'GET /api/v1/admin/watcher-events': () => [200, {
          total: 1, limit: 1, offset: 0, has_more: false, counts_by_kind: {},
          events: [{ ...stored, actor: 'other-staff@omniaura.ai' }], self_reported: true,
        }],
      })
      const actorConflict = await client.callTool({ name: 'record_watcher_event', arguments: arguments_ })
      expect(actorConflict.isError).toBe(true)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('settles an uncertain append when Platform canonicalizes UUID case and strips whitespace', async () => {
    const upperAgent = '11111111-1111-4111-8111-AAAAAAAAAAAA'
    const lowerAgent = upperAgent.toLowerCase()
    const stored = {
      ...watcherEvent,
      kind: 'observation' as const,
      summary: 'Observed agent delay',
      agent_id: lowerAgent,
      github_repo: null,
      issue_number: null,
      external_url: null,
      dedupe_key: null,
    }
    stubPlatform({
      'POST /api/v1/admin/watcher-events': () => [502, { detail: 'bad gateway' }],
      'GET /api/v1/admin/watcher-events': () => [200, {
        total: 1, limit: 1, offset: 0, has_more: false, counts_by_kind: {}, events: [stored], self_reported: true,
      }],
    })
    const { client, server } = await connect()
    try {
      const response = await client.callTool({
        name: 'record_watcher_event',
        arguments: {
          eventId: EVENT_ID.toUpperCase(),
          runId: 'watch-1',
          kind: 'observation',
          summary: '  Observed agent delay  ',
          agentId: upperAgent,
        },
      })
      expect(response.isError).not.toBe(true)
      expect(json(response)).toMatchObject({ created: false, event: { event_id: EVENT_ID, agent_id: lowerAgent } })
      expect(
        sameWatcherEvent(
          {
            run_id: ' watch-1 ', kind: 'observation', summary: '  Observed agent delay  ',
            agent_id: upperAgent, hotkey: null, github_repo: null, pr_number: null,
            issue_number: null, job_id: null, external_url: null, dedupe_key: null,
            details: {}, occurred_at: null, client_name: ' Ditto Code ',
          },
          stored,
          'staff@omniaura.ai',
        ),
      ).toBe(true)
      expect(
        sameWatcherEvent(
          {
            run_id: 'watch-1', kind: 'observation', summary: 'Observed agent delay',
            agent_id: upperAgent, hotkey: null, github_repo: null, pr_number: null,
            issue_number: null, job_id: null, external_url: null, dedupe_key: null,
            details: {}, occurred_at: null, client_name: 'Ditto Code',
          },
          { ...stored, summary: null, details: null, redacted_at: '2026-12-10T13:00:00Z' },
          'staff@omniaura.ai',
        ),
      ).toBe(false)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('refuses oversized ASCII-escaped details and scanPublicText blockers before Platform is called', async () => {
    const calls = stubPlatform({})
    const { client, server } = await connect()
    try {
      // 6000 'é' chars are ~12 KiB in UTF-8 JSON, but ~36 KiB when Python json.dumps escapes non-ASCII.
      const nonAscii = await client.callTool({
        name: 'record_watcher_event',
        arguments: { runId: 'watch-1', kind: 'decision', summary: 'non-ascii details', details: { note: 'é'.repeat(6000) } },
      })
      expect(nonAscii.isError).toBe(true)

      const secretInSummary = await client.callTool({
        name: 'record_watcher_event',
        arguments: {
          runId: 'watch-1',
          kind: 'observation',
          summary: 'Miner pasted ghp_abcdefghijklmnopqrstuvwxyz0123456789 in Discord',
        },
      })
      expect(secretInSummary.isError).toBe(true)
      const summaryErr = (secretInSummary.content as Array<{ text: string }>)[0]!.text
      expect(summaryErr).toContain('credential')
      expect(summaryErr).not.toContain('abcdefghijklmnopqrstuvwxyz0123456789')

      const secretInDetails = await client.callTool({
        name: 'record_watcher_event',
        arguments: {
          runId: 'watch-1',
          kind: 'observation',
          summary: 'Captured auth failure',
          details: { header: 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz.0123456789' },
        },
      })
      expect(secretInDetails.isError).toBe(true)
      const detailsErr = (secretInDetails.content as Array<{ text: string }>)[0]!.text
      expect(detailsErr).toContain('bearer_header')
      expect(detailsErr).not.toContain('abcdefghijklmnopqrstuvwxyz.0123456789')

      const presignedUrl = await client.callTool({
        name: 'record_watcher_event',
        arguments: {
          runId: 'watch-1',
          kind: 'observation',
          summary: 'Captured artifact URL',
          externalUrl: 'https://bucket.s3.amazonaws.com/a.tar.gz?X-Amz-Signature=deadbeef&X-Amz-Expires=300',
        },
      })
      expect(presignedUrl.isError).toBe(true)
      expect((presignedUrl.content as Array<{ text: string }>)[0]!.text).toContain('signed_url')

      expect(calls).toHaveLength(0)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('refuses a malformed event before Platform is called', async () => {
    const calls = stubPlatform({})
    const { client, server } = await connect()
    try {
      const response = await client.callTool({
        name: 'record_watcher_event',
        arguments: { runId: 'watch-1', kind: 'decision', summary: 'x', externalUrl: 'http://insecure.example' },
      })
      expect(response.isError).toBe(true)
      for (const badRepo of ['foo/..', 'foo/.', './bar', '../..', '--flag/x', 'org/-repo', 'a./repo', 'a.b/repo', 'org/repo.']) {
        const badEvent = await client.callTool({
          name: 'record_watcher_event',
          arguments: { runId: 'watch-1', kind: 'decision', summary: 'x', githubRepo: badRepo },
        })
        expect(badEvent.isError, badRepo).toBe(true)
        const badIssue = await client.callTool({
          name: 'prepare_github_issue',
          arguments: {
            repo: badRepo,
            title: 'Malformed repo test',
            summary: 'Should fail validation.',
            dedupeKey: 'bad-repo',
          },
        })
        expect(badIssue.isError, badRepo).toBe(true)
      }
      expect(calls).toHaveLength(0)
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('lists watcher events with exact filters', async () => {
    const calls = stubPlatform({
      'GET /api/v1/admin/watcher-events': () => [200, {
        total: 1, limit: 20, offset: 0, has_more: false, counts_by_kind: { issue_filed: 1 },
        events: [watcherEvent], self_reported: true,
      }],
    })
    const { client, server } = await connect()
    try {
      const response = await client.callTool({
        name: 'list_watcher_events',
        arguments: { runId: 'watch-1', dedupeKey: 'stuck:1', kind: 'issue_filed', limit: 20 },
      })
      expect(response.isError).not.toBe(true)
      expect(calls[0]!.query.get('run_id')).toBe('watch-1')
      expect(calls[0]!.query.get('dedupe_key')).toBe('stuck:1')
      expect(calls[0]!.query.get('kind')).toBe('issue_filed')
      expect(calls[0]!.query.get('limit')).toBe('20')
      expect(json(response)).toMatchObject({ total: 1, self_reported: true })
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('briefs a miner from public projections only', async () => {
    const calls = stubPlatform(profileRoutes)
    const { client, server } = await connect()
    try {
      const brief = json(await client.callTool({ name: 'get_miner_status_brief', arguments: { hotkey: MINER, limit: 1 } }))
      expect(brief).toMatchObject({ public_projection: true, found: true, hotkey: MINER, omitted_older_submissions: 1 })
      expect(brief.agents).toEqual([expect.objectContaining({ agent_id: AGENT_NEW, review_conclusion: 'pending' })])
      expect(brief.agents[0]).not.toHaveProperty('avatar_url')
      expect(calls.every((call) => call.method === 'GET' && call.path.startsWith('/api/v1/public/'))).toBe(true)

      const missing = json(await client.callTool({ name: 'get_miner_status_brief', arguments: { hotkey: OTHER } }))
      expect(missing).toMatchObject({ found: false, agents: [] })
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('blocks a miner reply that names another miner or overflows Discord', async () => {
    stubPlatform(profileRoutes)
    const { client, server } = await connect()
    try {
      const ok = json(await client.callTool({
        name: 'prepare_miner_reply',
        arguments: { hotkey: MINER, channel: 'discord', draft: `Your new agent (${MINER}) is under review; 2 of 3 scores are in.` },
      }))
      expect(ok).toMatchObject({ ready: true, blockers: [], sends_nothing: true })
      expect(ok.miner_status).toMatchObject({ found: true })

      const leaky = json(await client.callTool({
        name: 'prepare_miner_reply',
        arguments: { hotkey: MINER, channel: 'discord', draft: `You copied ${OTHER}. ${'x'.repeat(2000)}` },
      }))
      expect(leaky.ready).toBe(false)
      expect(leaky.blockers.map((finding: { rule: string }) => finding.rule)).toEqual(
        expect.arrayContaining(['other_ss58_address', 'too_long_for_channel']),
      )
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('prepares a deduplicated issue without calling Platform or GitHub', async () => {
    const calls = stubPlatform({})
    const { client, server } = await connect()
    try {
      const prepared = json(await client.callTool({
        name: 'prepare_github_issue',
        arguments: {
          title: 'Screening stuck in building for 3h',
          summary: 'Two submissions have been in building since 09:00 UTC.',
          evidence: ['list_stuck_submissions shows 2 rows older than 180 minutes'],
          agentIds: [AGENT_NEW],
          labels: ['screener'],
          dedupeKey: 'stuck-building:2026-12-10',
          runId: 'watch-1',
        },
      }))
      expect(calls).toHaveLength(0)
      expect(prepared).toMatchObject({ ready: true, repo: 'ditto-assistant/ditto-subnet', files_nothing: true })
      expect(prepared.fingerprint).toMatch(/^[0-9a-f]{16}$/)
      expect(prepared.body).toContain(`<!-- backroom-watcher:${prepared.fingerprint} -->`)
      expect(prepared.body).toContain(`\`${AGENT_NEW}\``)
      expect(prepared.dedupe_check.gh).toContain(`"backroom-watcher:${prepared.fingerprint}" in:body`)
      expect(prepared.dedupe_check.watcher_log.arguments).toEqual({ dedupeKey: 'stuck-building:2026-12-10', kind: 'issue_filed' })
      expect(prepared.create.gh).toEqual(expect.arrayContaining(['--body-file', '-', '--label', 'screener']))

      const again = json(await client.callTool({
        name: 'prepare_github_issue',
        arguments: { title: 'A different title here', summary: 'Different words.', dedupeKey: 'stuck-building:2026-12-10' },
      }))
      expect(again.fingerprint).toBe(prepared.fingerprint)

      const leaky = json(await client.callTool({
        name: 'prepare_github_issue',
        arguments: {
          title: 'Leaked artifact link here',
          summary: 'See https://bucket.example/a.tgz?X-Amz-Signature=abc123&X-Amz-Expires=60',
          dedupeKey: 'leak',
        },
      }))
      expect(leaky.ready).toBe(false)
      expect(leaky.blockers[0].rule).toBe('signed_url')
    } finally {
      await client.close()
      await server.close()
    }
  })

  it('prepares a miner PR review request that excludes the author and never merges', async () => {
    const calls = stubPlatform({
      [`GET /api/v1/public/github-link/${MINER}`]: () => [200, { netuid: 118, enabled: true, link: link(MINER, 101, 'miner-one') }],
      [`GET /api/v1/public/cla/status/${MINER}`]: () => [200, { netuid: 118, mode: 'shadow', current: null, signature: null, is_current: false }],
      [`GET /api/v1/public/github-link/${OTHER}`]: () => [200, { netuid: 118, enabled: true, link: null }],
      'GET /api/v1/public/github-account/202': () => [200, { netuid: 118, enabled: true, link: link(AUTHOR, 202, 'pr-author') }],
      [`GET /api/v1/public/cla/status/${AUTHOR}`]: () => [200, { netuid: 118, mode: 'shadow', current: null, signature: null, is_current: false }],
    })
    const { client, server } = await connect()
    try {
      const prepared = json(await client.callTool({
        name: 'prepare_pr_review_request',
        arguments: {
          prNumber: 3800,
          prAuthorGithubUserId: 202,
          reviewers: [{ hotkey: MINER }, { hotkey: OTHER }, { githubUserId: 202 }, { hotkey: MINER }],
          note: 'This changes the starter kit tool loop you build on.',
        },
      }))
      expect(prepared.ready).toBe(true)
      expect(prepared.reviewers).toEqual([expect.objectContaining({ github_user_id: 101, recorded_login: 'miner-one', hotkey: MINER })])
      expect(prepared.excluded.map((row: { reason: string }) => row.reason)).toEqual(
        ['no_verified_github_link', 'pr_author', 'duplicate'],
      )
      expect(prepared.comment_body).toContain('@miner-one')
      expect(prepared.comment_body).not.toContain('@pr-author')
      expect(prepared.merge_policy).toMatchObject({ requester_may_merge: false, requester_may_approve: false })
      expect(prepared.commands.resolve_logins).toEqual([['gh', 'api', 'user/101', '--jq', '.login']])
      expect(prepared.pr_url).toBe('https://github.com/ditto-assistant/ditto-subnet/pull/3800')
      expect(calls.every((call) => call.method === 'GET')).toBe(true)

      const none = json(await client.callTool({
        name: 'prepare_pr_review_request',
        arguments: { prNumber: 3800, reviewers: [{ hotkey: OTHER }] },
      }))
      expect(none.ready).toBe(false)
      expect(none.blockers.map((finding: { rule: string }) => finding.rule)).toContain('no_reviewers')
      expect(none.warnings.map((finding: { rule: string }) => finding.rule)).toContain('pr_author_unknown')
    } finally {
      await client.close()
      await server.close()
    }
  })
})
