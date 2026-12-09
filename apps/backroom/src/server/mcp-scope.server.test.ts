import { describe, expect, it } from 'vitest'
import { BACKROOM_ARTIFACT_SCOPE, BACKROOM_WRITE_SCOPE } from './mcp.server'
import {
  callsWriteTool,
  insufficientScopeResponse,
  requiredScopesForRequest,
} from './mcp-scope.server'

describe('MCP scope challenges', () => {

  it('requires write scope for one paid conversation retry', async () => {
    const request = new Request('https://backroom.dittobench.ai/mcp', {
      method: 'POST', body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call',
        params: { name: 'authorize_conversation_retry', arguments: {} } }),
    })
    expect(await requiredScopesForRequest(request)).toEqual([BACKROOM_WRITE_SCOPE])
  })

  it('does not challenge read tools', async () => {
    const request = new Request('https://backroom.dittobench.ai/mcp', {
      method: 'POST',
      body: JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'tools/call',
        params: { name: 'get_queue_policy_settings', arguments: {} },
      }),
    })
    expect(await callsWriteTool(request)).toBe(false)
  })

  it('keeps the text-free L4 cohort on ordinary read scope', async () => {
    const request = new Request('https://backroom.dittobench.ai/mcp', {
      method: 'POST',
      body: JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'tools/call',
        params: { name: 'list_screening_adjudication_attempts', arguments: {} },
      }),
    })
    expect(await callsWriteTool(request)).toBe(false)
    expect(await requiredScopesForRequest(request)).toEqual([])
  })

  it('returns a dedicated step-up challenge for artifact access', () => {
    const response = insufficientScopeResponse(
      new Request('https://backroom.dittobench.ai/mcp'),
      BACKROOM_ARTIFACT_SCOPE,
    )
    expect(response.status).toBe(403)
    expect(response.headers.get('WWW-Authenticate')).toContain(
      'scope="backroom:read backroom:artifact:read"',
    )
  })
})
