import '@tanstack/react-start/server-only'
import type { z } from 'zod'
import {
  listWatcherEventsInputSchema,
  minerStatusBriefInputSchema,
  prepareGithubIssueInputSchema,
  prepareMinerReplyInputSchema,
  preparePrReviewRequestInputSchema,
  publicAgentSummarySchema,
  publicMinerProfileSchema,
  recordWatcherEventInputSchema,
  watcherEventPageSchema,
  watcherEventRecordResponseSchema,
  type watcherEventSchema,
} from '../lib/watcher.schemas'
import { scanPublicText, type PublicTextFinding } from '../lib/public-text-guard'
import { PlatformAdminError, platformAdminRequest } from './ditto.server'
import { platformAdminWrite } from './platform-write'
import { fetchGithubContributor, fetchMinerClaStatus, fetchMinerGithubLink } from './admin.service'

// Subnet-watcher helpers. The event log is Platform's append-only
// watcher_events table; every other helper here only reads and prepares.
// Nothing in this module sends a message, files an issue, comments on or
// merges a pull request, or changes subnet state.

const WATCHER_EVENTS_PATH = '/api/v1/admin/watcher-events'

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}

async function sha256Hex(value: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

// ── Event log ──────────────────────────────────────────────────────────────

/** JSON with sorted object keys, so a JSONB round trip compares equal. */
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([left], [right]) => (left < right ? -1 : 1))
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonicalJson(item)}`).join(',')}}`
  }
  return JSON.stringify(value)
}

type WatcherEventBody = {
  run_id: string; kind: string; summary: string; agent_id: string | null; hotkey: string | null
  github_repo: string | null; pr_number: number | null; issue_number: number | null; job_id: string | null
  external_url: string | null; dedupe_key: string | null; details: Record<string, unknown>
  occurred_at: string | null; client_name: string | null
}

/**
 * Whether a stored event is this exact request, field for field. Read back
 * after an uncertain write, a different payload under the same eventId must
 * read as a conflict, never as this write having applied.
 */
export function sameWatcherEvent(
  body: WatcherEventBody,
  event: z.infer<typeof watcherEventSchema>,
  actor?: string,
) {
  if (actor !== undefined && event.actor.trim() !== actor.trim()) return false
  if (event.redacted_at !== null || event.summary === null || event.details === null) return false
  const fields = [
    'run_id', 'kind', 'summary', 'agent_id', 'hotkey', 'github_repo', 'pr_number',
    'issue_number', 'job_id', 'external_url', 'dedupe_key', 'client_name',
  ] as const
  if (
    fields.some((field) => {
      const requested = body[field]
      const stored = event[field]
      if (typeof requested === 'string' && typeof stored === 'string') {
        if (field === 'agent_id') return requested.trim().toLowerCase() !== stored.trim().toLowerCase()
        return requested.trim() !== stored.trim()
      }
      return requested !== stored
    })
  ) return false
  if (canonicalJson(body.details) !== canonicalJson(event.details)) return false
  const instant = (value: string | null) => (value === null ? null : Date.parse(value))
  return instant(body.occurred_at) === instant(event.occurred_at)
}

export async function fetchWatcherEvents(rawInput: unknown) {
  const input = listWatcherEventsInputSchema.parse(rawInput ?? {})
  const query = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  const filters: Array<[string, string | number | undefined]> = [
    ['run_id', input.runId], ['kind', input.kind], ['agent_id', input.agentId],
    ['hotkey', input.hotkey], ['dedupe_key', input.dedupeKey], ['github_repo', input.githubRepo],
    ['pr_number', input.prNumber], ['issue_number', input.issueNumber], ['job_id', input.jobId],
    ['since', input.since],
  ]
  for (const [key, value] of filters) if (value !== undefined) query.set(key, String(value))
  return watcherEventPageSchema.parse(await platformAdminRequest(`${WATCHER_EVENTS_PATH}?${query}`, { retries: 1 }))
}

export async function recordWatcherEvent(actor: string, clientName: string, rawInput: unknown) {
  const input = recordWatcherEventInputSchema.parse(rawInput)
  const scan = scanPublicText(
    [input.summary, JSON.stringify(input.details), input.externalUrl ?? ''].join('\n'),
    'public_repo',
  )
  if (scan.blockers.length > 0) {
    const reasons = scan.blockers
      .map((finding) => `${finding.rule} (${finding.excerpt}): ${finding.detail}`)
      .join('; ')
    throw new Error(
      `Refused to record watcher event because summary, details, or externalUrl matched sensitive-text blockers: ${reasons}`,
    )
  }
  // A generated id is returned on every outcome so an uncertain write can be
  // retried under the same id instead of recording the event twice.
  const eventId = (input.eventId ?? crypto.randomUUID()).toLowerCase()
  const client = clientName.trim().slice(0, 200)
  const body: WatcherEventBody & { event_id: string } = {
    event_id: eventId,
    run_id: input.runId,
    kind: input.kind,
    summary: input.summary,
    agent_id: input.agentId ?? null,
    hotkey: input.hotkey ?? null,
    github_repo: input.githubRepo ?? null,
    pr_number: input.prNumber ?? null,
    issue_number: input.issueNumber ?? null,
    job_id: input.jobId ?? null,
    external_url: input.externalUrl ?? null,
    dedupe_key: input.dedupeKey ?? null,
    details: input.details,
    occurred_at: input.occurredAt ?? null,
    client_name: client || null,
  }
  type Recorded = z.infer<typeof watcherEventRecordResponseSchema>
  const outcome = await platformAdminWrite<Recorded>(WATCHER_EVENTS_PATH, { actor, body }, {
    parse: (payload) => watcherEventRecordResponseSchema.safeParse(payload).data ?? null,
    readBack: async () => {
      const query = new URLSearchParams({ event_id: eventId, limit: '1', offset: '0' })
      const page = watcherEventPageSchema.parse(await platformAdminRequest(`${WATCHER_EVENTS_PATH}?${query}`))
      const event = page.events[0]
      if (!event) return { state: 'absent' }
      if (sameWatcherEvent(body, event, actor)) return { state: 'applied', value: { created: false, event } }
      return { state: 'superseded', detail: `eventId ${eventId} already holds a different event` }
    },
    retryHint: `retry with eventId ${eventId}.`,
  })
  if (outcome.state === 'committed') return { ...outcome.value, self_reported: true as const }
  throw new Error(
    `The watcher event may have been recorded (${outcome.reason}). Retry record_watcher_event with ` +
      `eventId ${eventId} and the same input: an identical replay returns the recorded event.`,
    { cause: outcome.cause },
  )
}

// ── Miner-facing status ────────────────────────────────────────────────────

type MinerStatusBrief = Awaited<ReturnType<typeof fetchMinerStatusBrief>>

/**
 * Public projections only: the same miner profile and agent summaries any
 * miner reads from dittobench.ai, so every field is safe to quote back to the
 * miner. Private review evidence, source, seeds and other miners' data are
 * never fetched here.
 */
export async function fetchMinerStatusBrief(rawInput: unknown) {
  const input = minerStatusBriefInputSchema.parse(rawInput)
  let profile: z.infer<typeof publicMinerProfileSchema>
  try {
    profile = publicMinerProfileSchema.parse(
      await platformAdminRequest(`/api/v1/public/miners/${encodeURIComponent(input.hotkey)}`, { retries: 1 }),
    )
  } catch (error) {
    if (error instanceof PlatformAdminError && error.status === 404) {
      return {
        public_projection: true as const,
        found: false,
        hotkey: input.hotkey,
        detail: 'No public miner profile or submission for this hotkey. A miner who has never uploaded, or who typed the wrong hotkey, reads the same.',
        agents: [],
        agent_errors: [],
        submissions_in_window: 0,
        omitted_older_submissions: 0,
      }
    }
    throw error
  }
  const newest = [...profile.submissions]
    .sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at))
  const selected = newest.slice(0, input.limit)
  const settled = await Promise.allSettled(selected.map(async (row) => publicAgentSummarySchema.parse(
    await platformAdminRequest(`/api/v1/public/agent/${encodeURIComponent(row.agent_id)}/summary`, { retries: 1 }),
  )))
  const agents: Array<Record<string, unknown>> = []
  const agentErrors: Array<{ agent_id: string; error: string }> = []
  settled.forEach((outcome, index) => {
    if (outcome.status === 'fulfilled') {
      const { avatar_url: _avatar, ...summary } = outcome.value as Record<string, unknown>
      agents.push(summary)
    } else {
      agentErrors.push({ agent_id: selected[index]!.agent_id, error: errorMessage(outcome.reason) })
    }
  })
  return {
    public_projection: true as const,
    found: true,
    hotkey: profile.miner_hotkey,
    agents,
    agent_errors: agentErrors,
    // Platform's profile window is the miner's 25 newest uploads.
    submissions_in_window: profile.submissions.length,
    omitted_older_submissions: Math.max(0, newest.length - selected.length),
  }
}

const CHANNEL_LIMITS: Record<z.infer<typeof prepareMinerReplyInputSchema>['channel'], number> = {
  discord: 2000,
  discord_dm: 2000,
  github: 65_536,
  email: 20_000,
}

export async function prepareMinerReply(rawInput: unknown) {
  const input = prepareMinerReplyInputSchema.parse(rawInput)
  let status: MinerStatusBrief | null = null
  let statusError: string | null = null
  try {
    status = await fetchMinerStatusBrief({ hotkey: input.hotkey, limit: 5 })
  } catch (error) {
    statusError = errorMessage(error)
  }
  const allowed = [input.hotkey, ...(status?.found ? [status.hotkey] : [])]
  const scan = scanPublicText(input.draft, 'miner', allowed)
  const blockers: PublicTextFinding[] = [...scan.blockers]
  const limit = CHANNEL_LIMITS[input.channel]
  if (input.draft.length > limit) {
    blockers.push({
      rule: 'too_long_for_channel',
      detail: `${input.channel} accepts at most ${limit} characters; split the reply or shorten it.`,
      excerpt: `${input.draft.length} characters`,
    })
  }
  return {
    ready: blockers.length === 0,
    channel: input.channel,
    length: input.draft.length,
    blockers,
    warnings: scan.warnings,
    miner_status: status,
    miner_status_error: statusError,
    sends_nothing: true as const,
    next_step:
      'Backroom never sends. Post through the channel\'s own tool, then call record_watcher_event ' +
      'with kind=miner_reply and this hotkey so the reply is auditable.',
  }
}

// ── GitHub issue filing ────────────────────────────────────────────────────

const LABEL = /^[\w .:/+-]{1,50}$/
export const WATCHER_ISSUE_MARKER = 'backroom-watcher'

export async function prepareGithubIssue(rawInput: unknown) {
  const input = prepareGithubIssueInputSchema.parse(rawInput)
  const fingerprint = (await sha256Hex(`${input.repo}\n${input.dedupeKey}`)).slice(0, 16)
  const marker = `${WATCHER_ISSUE_MARKER}:${fingerprint}`
  const sections = [`## Summary\n\n${input.summary}`]
  if (input.evidence.length) sections.push(`## Evidence\n\n${input.evidence.map((line) => `- ${line}`).join('\n')}`)
  if (input.expected) sections.push(`## Expected\n\n${input.expected}`)
  if (input.actual) sections.push(`## Actual\n\n${input.actual}`)
  if (input.agentIds.length) {
    sections.push(`## Affected agents\n\n${input.agentIds.map((id) => `- \`${id}\``).join('\n')}`)
  }
  const footer = [
    '---',
    `_Prepared by the SN118 subnet watcher${input.runId ? ` (run \`${input.runId}\`)` : ''}. ` +
      'Evidence here is limited to public data; private review evidence stays in Backroom._',
    `<!-- ${marker} -->`,
  ].join('\n')
  const body = `${sections.join('\n\n')}\n\n${footer}\n`

  const scan = scanPublicText(`${input.title}\n${body}`, 'public_repo')
  const blockers: PublicTextFinding[] = [...scan.blockers]
  for (const label of input.labels) {
    if (!LABEL.test(label)) {
      blockers.push({ rule: 'invalid_label', detail: 'Labels may use letters, digits, spaces and . : / + - _ only.', excerpt: label.slice(0, 50) })
    }
  }
  const labels = [...new Set(input.labels)]
  return {
    ready: blockers.length === 0,
    blockers,
    warnings: scan.warnings,
    repo: input.repo,
    title: input.title,
    body,
    labels,
    dedupe_key: input.dedupeKey,
    fingerprint,
    dedupe_check: {
      // Search both the watcher log and GitHub before filing: the log covers
      // issues filed by this watcher, GitHub covers one filed by anyone else
      // with the same marker.
      watcher_log: { tool: 'list_watcher_events', arguments: { dedupeKey: input.dedupeKey, kind: 'issue_filed' } },
      gh: ['gh', 'issue', 'list', '--repo', input.repo, '--state', 'all', '--search', `"${marker}" in:body`, '--json', 'number,url,state,title'],
    },
    create: {
      gh: ['gh', 'issue', 'create', '--repo', input.repo, '--title', input.title, '--body-file', '-',
        ...labels.flatMap((label) => ['--label', label])],
      body_on_stdin: true,
      labels_must_exist: labels.length > 0,
    },
    files_nothing: true as const,
    next_step:
      'Backroom files nothing. If neither dedupe check finds an issue, create it with the command above, ' +
      'then call record_watcher_event with kind=issue_filed, issueNumber, externalUrl and this dedupeKey.',
  }
}

// ── PR review requests from miners ─────────────────────────────────────────

type Reviewer = z.infer<typeof preparePrReviewRequestInputSchema>['reviewers'][number]
type ResolvedReviewer = {
  github_user_id: number
  recorded_login: string
  hotkey: string
  link_id: string
  cla: { mode: string; is_current: boolean } | null
}

async function resolveReviewer(reviewer: Reviewer): Promise<ResolvedReviewer | { reason: string }> {
  if (reviewer.hotkey !== undefined) {
    const status = await fetchMinerGithubLink({ hotkey: reviewer.hotkey })
    if (!status.enabled) return { reason: 'github_linking_disabled' }
    if (!status.link || status.link.revoked_at) return { reason: 'no_verified_github_link' }
    let cla: ResolvedReviewer['cla'] = null
    try {
      const consent = await fetchMinerClaStatus({ hotkey: reviewer.hotkey })
      cla = { mode: consent.mode, is_current: consent.is_current }
    } catch {
      cla = null
    }
    return {
      github_user_id: status.link.github_user_id,
      recorded_login: status.link.github_login,
      hotkey: status.link.hotkey,
      link_id: status.link.link_id,
      cla,
    }
  }
  const identity = await fetchGithubContributor({ githubUserId: reviewer.githubUserId })
  if (!identity.link || identity.link.revoked_at) return { reason: 'no_verified_github_link' }
  return {
    github_user_id: identity.link.github_user_id,
    recorded_login: identity.link.github_login,
    hotkey: identity.link.hotkey,
    link_id: identity.link.link_id,
    cla: identity.cla ? { mode: identity.cla.mode, is_current: identity.cla.is_current } : null,
  }
}

export const PR_MERGE_POLICY = {
  requester_may_merge: false,
  requester_may_approve: false,
  requester_may_enable_auto_merge: false,
  rule:
    'A maintainer merges after review. The watcher or coding job that opened or requested review on ' +
    'this pull request never merges it, approves it, or enables auto-merge.',
} as const

export async function preparePrReviewRequest(rawInput: unknown) {
  const input = preparePrReviewRequestInputSchema.parse(rawInput)
  const settled = await Promise.allSettled(input.reviewers.map(resolveReviewer))
  const reviewers: ResolvedReviewer[] = []
  const excluded: Array<{ reviewer: Reviewer; reason: string }> = []
  const seen = new Set<number>()
  settled.forEach((outcome, index) => {
    const reviewer = input.reviewers[index]!
    if (outcome.status === 'rejected') {
      excluded.push({ reviewer, reason: `lookup_failed: ${errorMessage(outcome.reason)}` })
      return
    }
    const value = outcome.value
    if ('reason' in value) {
      excluded.push({ reviewer, reason: value.reason })
    } else if (input.prAuthorGithubUserId !== undefined && value.github_user_id === input.prAuthorGithubUserId) {
      excluded.push({ reviewer, reason: 'pr_author' })
    } else if (seen.has(value.github_user_id)) {
      excluded.push({ reviewer, reason: 'duplicate' })
    } else {
      seen.add(value.github_user_id)
      reviewers.push(value)
    }
  })

  const blockers: PublicTextFinding[] = []
  const warnings: PublicTextFinding[] = []
  if (input.note) {
    const scan = scanPublicText(input.note, 'public_repo')
    blockers.push(...scan.blockers)
    warnings.push(...scan.warnings)
  }
  if (!reviewers.length) {
    blockers.push({ rule: 'no_reviewers', detail: 'No reviewer has an active verified GitHub link.', excerpt: '' })
  }
  if (input.prAuthorGithubUserId === undefined) {
    warnings.push({
      rule: 'pr_author_unknown',
      detail: 'Pass prAuthorGithubUserId so the PR author is never asked to review their own pull request.',
      excerpt: '',
    })
  }

  const mentions = reviewers.map((reviewer) => `@${reviewer.recorded_login}`).join(' ')
  const comment = [
    `Requesting review from SN118 miners with verified GitHub links: ${mentions}`,
    ...(input.note ? ['', input.note] : []),
    '',
    'Please review the diff and leave comments or a review. A maintainer merges after review; ' +
      'the subnet watcher that requested this review never merges or approves pull requests.',
  ].join('\n')
  return {
    ready: blockers.length === 0,
    blockers,
    warnings,
    repo: input.repo,
    pr_number: input.prNumber,
    pr_url: `https://github.com/${input.repo}/pull/${input.prNumber}`,
    reviewers,
    excluded,
    comment_body: comment,
    commands: {
      // Logins are display labels recorded at link time; GitHub ids are the
      // identity. Resolve each current login before posting and replace the
      // mention when it changed.
      resolve_logins: reviewers.map((reviewer) => ['gh', 'api', `user/${reviewer.github_user_id}`, '--jq', '.login']),
      comment: ['gh', 'pr', 'comment', String(input.prNumber), '--repo', input.repo, '--body-file', '-'],
    },
    formal_review_requests:
      'GitHub accepts requested reviewers only from repository collaborators, so miners are mentioned in a comment. ' +
      'Never add a miner as a collaborator to make a formal request.',
    merge_policy: PR_MERGE_POLICY,
    posts_nothing: true as const,
    next_step:
      'Backroom posts nothing. Post comment_body with the comment command, then call record_watcher_event ' +
      `with kind=review_requested, githubRepo=${input.repo} and prNumber=${input.prNumber}.`,
  }
}
