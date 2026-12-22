import '@tanstack/react-start/server-only'

import { setResponseHeader } from '@tanstack/react-start/server'

import { athRulingsReadbackFailureSchema } from '../lib/admin.schemas'
import { parseJsonPreservingLargeIntegers } from '../lib/json-large-integers'

/**
 * Decode a response body without rounding 64-bit integers.
 *
 * This is the last point where the exact digits of a DittoBench dataset seed
 * still exist: a plain `JSON.parse` here rounds them to the nearest double and
 * no downstream schema can recover them. See `../lib/json-large-integers`.
 */
function decodeResponseBody(text: string): unknown {
  if (!text) return null
  try {
    return parseJsonPreservingLargeIntegers(text)
  } catch {
    return { message: text.slice(0, 240) }
  }
}

function errorMessage(payload: unknown, status: number) {
  if (payload && typeof payload === 'object') {
    const record = payload as Record<string, unknown>
    if (typeof record.message === 'string') return record.message
    if (typeof record.detail === 'string') return record.detail
    if (typeof record.error === 'string') return record.error
    if (record.error && typeof record.error === 'object') {
      const nested = record.error as Record<string, unknown>
      if (typeof nested.message === 'string') return nested.message
      if (typeof nested.description === 'string') return nested.description
    }
  }
  return `Ditto API request failed (${status})`
}

/**
 * A non-2xx answer from the platform's public ledger, carrying its status.
 *
 * The status is the whole point. The public ledger splits one submission across
 * a *settled* surface and an *in-progress* surface, and answers the wrong one
 * with 404 — so "404" from `/agent/{id}/scores` means "not settled yet", which
 * is a different fact from "no such agent". Without the status a caller can
 * only re-raise the platform's `detail` string, and an operator reading it
 * cannot tell a provisional submission from one that does not exist.
 */
export class PlatformPublicError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'PlatformPublicError'
    this.status = status
  }
}

/** True when a public read failed because the surface holds no such record. */
export function isPlatformPublicNotFound(error: unknown) {
  return error instanceof PlatformPublicError && error.status === 404
}

// The platform's public score ledger (/api/v1/public/*) is the same
// authoritative database that drives validator weights and the dittobench.ai
// dashboard, served without credentials. Score reads deliberately never
// attach the admin token: these tools are read-only by construction and a
// leaked response can never carry admin authority.
export async function platformPublicRequest(path: string) {
  const baseUrl = (
    process.env.DITTO_PLATFORM_API_BASE_URL ?? 'https://platform-api.heyditto.ai'
  ).replace(/\/$/, '')
  const response = await fetch(`${baseUrl}${path}`, {
    method: 'GET',
    headers: { Accept: 'application/json' },
    signal: AbortSignal.timeout(20_000),
  })

  try {
    setResponseHeader('Cache-Control', 'no-store')
    setResponseHeader('Vary', 'Cookie, Authorization')
  } catch {
    // Shared server helpers can run outside a TanStack response context.
  }

  const payload = decodeResponseBody(await response.text())
  if (!response.ok) {
    throw new PlatformPublicError(
      errorMessage(payload, response.status),
      response.status,
    )
  }
  return payload
}

/**
 * Why a platform admin call failed, so callers can write honest copy.
 *
 * Whether Platform may have acted is decided here, once, for every caller:
 * - nothing was sent: a plain Error (bad configuration, an invalid URL or
 *   header) or 'unreachable' (no connection was ever established);
 * - Platform answered: 'auth' (401/403), 'request' (any other 3xx/4xx; writes
 *   never follow redirects) or 'server' (5xx), each with its status;
 * - the request may have reached Platform without a definite answer:
 *   'timeout' or 'transport'.
 */
export type PlatformAdminFailure = 'unreachable' | 'timeout' | 'auth' | 'server' | 'request' | 'transport'

export class PlatformAdminError extends Error {
  readonly failure: PlatformAdminFailure
  readonly status: number | null
  /** Platform's machine-readable envelope `error_code`, when it sent one. */
  readonly errorCode: number | null

  constructor(
    failure: PlatformAdminFailure,
    message: string,
    status: number | null = null,
    errorCode: number | null = null,
  ) {
    super(message)
    this.name = 'PlatformAdminError'
    this.failure = failure
    this.status = status
    this.errorCode = errorCode
  }
}

function envelopeErrorCode(payload: unknown): number | null {
  if (!payload || typeof payload !== 'object') return null
  const code = (payload as Record<string, unknown>).error_code
  return typeof code === 'number' && Number.isInteger(code) ? code : null
}

function isTimeout(error: unknown, depth = 0): boolean {
  if (error instanceof DOMException && (error.name === 'TimeoutError' || error.name === 'AbortError')) return true
  // A body read can reject with a TypeError whose cause is the timeout.
  const cause = error instanceof Error ? error.cause : undefined
  return depth < 4 && cause !== undefined && isTimeout(cause, depth + 1)
}

// Connection-establishment failures: no byte of the request reached Platform.
// TLS certificate and handshake failures end the connection before the
// request is written, so they belong here too.
const NOT_CONNECTED = new Set([
  'ECONNREFUSED', 'ENOTFOUND', 'EAI_AGAIN', 'EHOSTUNREACH', 'ENETUNREACH', 'UND_ERR_CONNECT_TIMEOUT',
  'ERR_TLS_CERT_ALTNAME_INVALID', 'ERR_TLS_HANDSHAKE_TIMEOUT', 'ERR_SSL_WRONG_VERSION_NUMBER',
  'CERT_HAS_EXPIRED', 'CERT_NOT_YET_VALID', 'DEPTH_ZERO_SELF_SIGNED_CERT', 'SELF_SIGNED_CERT_IN_CHAIN',
  'UNABLE_TO_VERIFY_LEAF_SIGNATURE', 'UNABLE_TO_GET_ISSUER_CERT_LOCALLY',
])

type Coded = { code?: unknown; errors?: unknown } | null | undefined

function connectionError(path: string, error: unknown) {
  const detail = error instanceof Error ? error.message : String(error)
  const direct = error as Coded
  const cause = (error as { cause?: Coded } | null)?.cause
  // A connection tried at several addresses fails as an AggregateError whose
  // parts carry the codes, thrown directly or as the cause. A single failure
  // carries its code on the cause, or on the rejection itself.
  const parts = Array.isArray(direct?.errors)
    ? (direct.errors as Coded[])
    : Array.isArray(cause?.errors) ? (cause.errors as Coded[]) : []
  const codes = parts.length > 0 ? parts.map((part) => part?.code) : [cause?.code ?? direct?.code]
  // Never delivered only when every attempt is known to have failed before
  // connecting; a part with no code, or another code, may have been sent.
  const code = codes.every((item) => typeof item === 'string' && NOT_CONNECTED.has(item)) ? codes[0] : undefined
  return typeof code === 'string'
    ? new PlatformAdminError('unreachable', `The platform API could not be reached for ${path} (${code}): ${detail}`)
    : new PlatformAdminError('transport', `The platform API connection failed during ${path}: ${detail}`)
}

export const ADMIN_TOKEN_PREFIX = 'ditto-admin-v1'
export const MIN_ADMIN_SIGNING_KEY_LENGTH = 32
export const DEFAULT_SIGNED_ADMIN_TOKEN_TTL_SECONDS = 60
export const DEFAULT_ADMIN_SERVICE_ACTOR = 'backroom-service'

const ADMIN_KEY_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/
const ADMIN_ACTOR_PATTERN = /^[\x20-\x7e]{1,120}$/

function toBase64Url(bytes: Uint8Array): string {
  let binary = ''
  for (let index = 0; index < bytes.length; index += 1) {
    binary += String.fromCharCode(bytes[index]!)
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '')
}

export function hasPlatformAdminAuth(): boolean {
  return (
    (process.env.DITTO_ADMIN_SIGNING_KEY?.length ?? 0) >= MIN_ADMIN_SIGNING_KEY_LENGTH ||
    Boolean(process.env.DITTO_ADMIN_API_TOKEN ?? process.env.DITTO_PLATFORM_ADMIN_TOKEN)
  )
}

export async function mintSignedAdminToken(options: {
  secret: string
  keyId?: string
  actor: string
  ttlSeconds?: number
  nowSeconds?: number
  jti?: string
}): Promise<string> {
  const { secret } = options
  if (!secret || secret.length < MIN_ADMIN_SIGNING_KEY_LENGTH) {
    throw new Error(
      `DITTO_ADMIN_SIGNING_KEY must be at least ${MIN_ADMIN_SIGNING_KEY_LENGTH} characters`,
    )
  }
  const keyId = (options.keyId ?? 'primary').trim() || 'primary'
  if (!ADMIN_KEY_ID_PATTERN.test(keyId)) {
    throw new Error('DITTO_ADMIN_SIGNING_KEY_ID must be 1..64 identifier characters')
  }
  const actor = options.actor.trim()
  if (!ADMIN_ACTOR_PATTERN.test(actor)) {
    throw new Error('Admin actor must be 1..120 printable ASCII characters')
  }
  const ttlSeconds = options.ttlSeconds ?? DEFAULT_SIGNED_ADMIN_TOKEN_TTL_SECONDS
  if (!Number.isInteger(ttlSeconds) || ttlSeconds < 1 || ttlSeconds > 3600) {
    throw new Error('Signed admin token TTL must be an integer between 1 and 3600 seconds')
  }
  const iat = options.nowSeconds ?? Math.floor(Date.now() / 1000)
  if (!Number.isInteger(iat) || iat < 0) {
    throw new Error('Signed admin token timestamp must be a non-negative integer')
  }
  const exp = iat + ttlSeconds
  const jti = options.jti ?? crypto.randomUUID()

  const encoder = new TextEncoder()
  const payload = {
    v: 1,
    kid: keyId,
    sub: actor,
    iat,
    exp,
    jti,
  }
  const payloadB64 = toBase64Url(encoder.encode(JSON.stringify(payload)))
  const signingInput = `${ADMIN_TOKEN_PREFIX}.${payloadB64}`
  const key = await crypto.subtle.importKey(
    'raw',
    encoder.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  )
  const signature = await crypto.subtle.sign('HMAC', key, encoder.encode(signingInput))
  return `${signingInput}.${toBase64Url(new Uint8Array(signature))}`
}

function resolveLegacyAdminCredentials(
  actor: string | undefined,
  notConfiguredMessage: string,
): { bearer: string; actorHeader: string | undefined } {
  const legacyToken =
    process.env.DITTO_ADMIN_API_TOKEN ??
    process.env.DITTO_PLATFORM_ADMIN_TOKEN
  if (!legacyToken) {
    throw new Error(notConfiguredMessage)
  }
  return { bearer: legacyToken, actorHeader: actor }
}

async function resolveSignedAdminCredentials(
  signingKey: string,
  actor: string | undefined,
): Promise<{ bearer: string; actorHeader: string }> {
  if (signingKey.length < MIN_ADMIN_SIGNING_KEY_LENGTH) {
    throw new Error(
      `DITTO_ADMIN_SIGNING_KEY must be at least ${MIN_ADMIN_SIGNING_KEY_LENGTH} characters`,
    )
  }
  const subActor = actor?.trim() || DEFAULT_ADMIN_SERVICE_ACTOR
  const keyId = process.env.DITTO_ADMIN_SIGNING_KEY_ID?.trim() || 'primary'
  const bearer = await mintSignedAdminToken({
    secret: signingKey,
    keyId,
    actor: subActor,
    ttlSeconds: DEFAULT_SIGNED_ADMIN_TOKEN_TTL_SECONDS,
  })
  return { bearer, actorHeader: subActor }
}

export function operatorProofConfigured(): boolean {
  return (process.env.BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET?.length ?? 0) >= 32
}

export async function platformAdminRequest(
  path: string,
  options: {
    method?: string
    body?: unknown
    actor?: string
    /** Bind a fixture mutation to this authenticated Backroom session. */
    operatorProof?: boolean
    timeoutMs?: number
    /**
     * Extra attempts after a timeout or a 5xx. GET only, and asserted so: a
     * retried rollout POST would be a second attempt to start, supersede, or
     * activate a benchmark, which is exactly the thing the confirmation
     * phrases exist to make deliberate.
     */
    retries?: number
  } = {},
) {
  const baseUrl = (
    process.env.DITTO_PLATFORM_API_BASE_URL ?? 'https://platform-api.heyditto.ai'
  ).replace(/\/$/, '')
  const method = options.method ?? 'GET'
  const actor = options.operatorProof ? options.actor?.trim().toLowerCase() : options.actor
  const signingKey = process.env.DITTO_ADMIN_SIGNING_KEY
  const { bearer, actorHeader } = signingKey
    ? await resolveSignedAdminCredentials(signingKey, actor)
    : resolveLegacyAdminCredentials(
        actor,
        'Screening quarantine administration is not configured in Backroom',
      )
  const body = options.body === undefined ? undefined : JSON.stringify(options.body)
  let operatorProof: string | undefined
  if (options.operatorProof) {
    const secret = process.env.BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET
    if (!secret || secret.length < 32 || !actor || (method !== 'GET' && !body)) {
      throw new Error('Backroom fixture operator proof is not configured')
    }
    const timestamp = Math.floor(Date.now() / 1000)
    const bytes = new TextEncoder()
    const digest = await crypto.subtle.digest('SHA-256', bytes.encode(body ?? ''))
    const hex = (value: ArrayBuffer) =>
      Array.from(new Uint8Array(value), (byte) => byte.toString(16).padStart(2, '0')).join('')
    const message = `${timestamp}\n${actor}\n${method}\n${path}\n${hex(digest)}`
    const key = await crypto.subtle.importKey(
      'raw', bytes.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'],
    )
    operatorProof = `${timestamp}:${hex(await crypto.subtle.sign('HMAC', key, bytes.encode(message)))}`
  }
  const timeoutMs = options.timeoutMs ?? 20_000
  const retries = options.retries ?? 0
  if (retries > 0 && method !== 'GET') {
    throw new Error(`refusing to retry a ${method} to ${path}: it is not idempotent`)
  }

  // Validate the URL and headers before sending, so an invalid base URL or
  // header value is a plain Error that never reached Platform rather than a
  // fetch rejection that reads as a possibly delivered request.
  const url = new URL(`${baseUrl}${path}`).href
  const headers = {
    Accept: 'application/json',
    Authorization: `Bearer ${bearer}`,
    ...(actorHeader ? { 'X-Admin-Actor': actorHeader } : {}),
    ...(operatorProof ? { 'X-Backroom-Operator-Proof': operatorProof } : {}),
    ...(options.body === undefined ? {} : { 'Content-Type': 'application/json' }),
  }
  new Headers(headers)

  let attempt = 0
  for (;;) {
    let response: Response
    try {
      response = await fetch(url, {
        method,
        headers,
        body,
        // Proofs bind the original path. Writes also must not redirect: fetch
        // could replay a POST as a bodyless GET and report it as the write.
        redirect: operatorProof || method !== 'GET' ? 'manual' : 'follow',
        signal: AbortSignal.timeout(timeoutMs),
      })
    } catch (error) {
      if (!isTimeout(error)) throw connectionError(path, error)
      if (attempt++ < retries) continue
      throw new PlatformAdminError(
        'timeout',
        `The platform API did not answer ${path} within ${Math.round(
          timeoutMs / 1000,
        )}s${retries > 0 ? ` (${attempt} attempts)` : ''}.`,
      )
    }

    try {
      setResponseHeader('Cache-Control', 'no-store')
      setResponseHeader('Vary', 'Cookie, Authorization')
    } catch {
      // Shared server helpers can run outside a TanStack response context.
    }

    let text: string
    try {
      text = await response.text()
    } catch (error) {
      // A failed status is already known without its body: classify it below
      // rather than reporting a definite rejection as a lost connection.
      if (!response.ok) {
        text = ''
      } else {
        // Platform has answered, so the request reached it: a body that fails
        // now is a lost answer, whatever code it carries, never 'unreachable'.
        if (!isTimeout(error)) {
          throw new PlatformAdminError(
            'transport',
            `The platform API answer to ${path} was lost: ${error instanceof Error ? error.message : String(error)}`,
          )
        }
        if (attempt++ < retries) continue
        throw new PlatformAdminError(
          'timeout',
          `The platform API did not finish answering ${path} within ${Math.round(
            timeoutMs / 1000,
          )}s${retries > 0 ? ` (${attempt} attempts)` : ''}.`,
        )
      }
    }
    // Only a write can stop at a redirect; a GET that ends in 3xx (a 304, or a
    // redirect without a location) is an ordinary failed read.
    // A write that meets a redirect was still delivered: the server may have
    // applied it before redirecting (a 303 after a POST), so its outcome is
    // left to the caller's read-back, never reported as refused.
    if (response.type === 'opaqueredirect' || (method !== 'GET' && response.status >= 300 && response.status < 400)) {
      throw new PlatformAdminError(
        'transport',
        `The platform API answered ${method} ${path} with a redirect, which was not followed; the write may have been applied.`,
        response.status || null,
      )
    }
    const payload = decodeResponseBody(text)
    if (response.ok) return payload
    if (response.status >= 500 && attempt++ < retries) continue
    let message = errorMessage(payload, response.status)
    if (method === 'POST' && path === '/api/v1/admin/ath-rulings/batch-execute' && response.status === 503) {
      const detail = payload && typeof payload === 'object' && 'detail' in payload ? payload.detail : null
      const retained = athRulingsReadbackFailureSchema.safeParse(detail)
      if (retained.success) {
        message = `Board read failed after ruling processing; inspect all item outcomes before any retry. Retained outcomes: ${JSON.stringify(retained.data)}`
      }
    }
    if (response.status === 401 || response.status === 403) {
      throw new PlatformAdminError('auth', message, response.status)
    }
    throw new PlatformAdminError(
      response.status >= 500 ? 'server' : 'request',
      message,
      response.status,
      envelopeErrorCode(payload),
    )
  }
}

/** Read one private binary artifact without exposing the Platform bearer. */
export async function platformAdminBinaryRequest(
  path: string,
  options: { timeoutMs?: number; maxBytes?: number; actor?: string } = {},
) {
  const baseUrl = (
    process.env.DITTO_PLATFORM_API_BASE_URL ?? 'https://platform-api.heyditto.ai'
  ).replace(/\/$/, '')
  const signingKey = process.env.DITTO_ADMIN_SIGNING_KEY
  const { bearer, actorHeader } = signingKey
    ? await resolveSignedAdminCredentials(signingKey, options.actor)
    : resolveLegacyAdminCredentials(
        options.actor,
        'Platform administration is not configured in Backroom',
      )
  const response = await fetch(`${baseUrl}${path}`, {
    method: 'GET',
    headers: {
      Accept: 'application/octet-stream',
      Authorization: `Bearer ${bearer}`,
      ...(actorHeader ? { 'X-Admin-Actor': actorHeader } : {}),
    },
    signal: AbortSignal.timeout(options.timeoutMs ?? 20_000),
  })
  if (!response.ok) {
    const payload = decodeResponseBody(await response.text())
    const message = errorMessage(payload, response.status)
    throw new PlatformAdminError(
      response.status === 401 || response.status === 403
        ? 'auth'
        : response.status >= 500
          ? 'server'
          : 'request',
      message,
      response.status,
    )
  }
  const declaredLength = Number(response.headers.get('content-length') ?? '0')
  const maxBytes = options.maxBytes ?? 2 * 1024 * 1024
  if (Number.isFinite(declaredLength) && declaredLength > maxBytes) {
    throw new Error(`Runtime profile is ${declaredLength} bytes; inline download is capped at ${maxBytes}`)
  }
  const bytes = new Uint8Array(await response.arrayBuffer())
  if (bytes.byteLength > maxBytes) {
    throw new Error(`Runtime profile is ${bytes.byteLength} bytes; inline download is capped at ${maxBytes}`)
  }
  return {
    bytes,
    sha256: response.headers.get('x-profile-sha256'),
  }
}
