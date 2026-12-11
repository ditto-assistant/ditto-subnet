import { z } from 'zod'

// Subnet-watcher support: the append-only event log Platform keeps
// (/api/v1/admin/watcher-events) and the inputs of the prepare-only helpers
// a watcher uses before it acts outside the subnet. None of these helpers
// sends, files, comments or merges anything.

export const WATCHER_EVENT_KINDS = [
  'observation',
  'decision',
  'miner_reply',
  'issue_filed',
  'job_dispatched',
  'review_requested',
  'skipped',
  'error',
] as const
export const watcherEventKindSchema = z.enum(WATCHER_EVENT_KINDS)

const text200 = z.string().trim().min(1).max(200)
const githubRepo = z.string().trim().regex(/^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\/(?!-)(?!\.)(?!.*\.\.)(?!.*\.$)[A-Za-z0-9_.-]+$/).max(200)
const positiveInt = z.number().int().positive().max(2_147_483_647)
const httpsUrl = z.string().trim().max(2048).regex(/^https:\/\/\S+$/)
const DETAILS_MAX_BYTES = 16 * 1024

export const DEFAULT_GITHUB_REPO = 'ditto-assistant/ditto-subnet'

export const recordWatcherEventInputSchema = z.object({
  eventId: z.string().uuid().optional(),
  runId: text200,
  kind: watcherEventKindSchema,
  summary: z.string().trim().min(1).max(4000),
  agentId: z.string().uuid().optional(),
  hotkey: z.string().trim().min(1).max(128).optional(),
  githubRepo: githubRepo.optional(),
  prNumber: positiveInt.optional(),
  issueNumber: positiveInt.optional(),
  jobId: text200.optional(),
  externalUrl: httpsUrl.optional(),
  dedupeKey: text200.optional(),
  details: z.record(z.string(), z.unknown()).default({}).refine(
    (value) => {
      const json = JSON.stringify(value)
      const asciiJson = json.replace(/[\u007f-\uffff]/g, (ch) =>
        `\\u${ch.charCodeAt(0).toString(16).padStart(4, '0')}`,
      )
      return new TextEncoder().encode(asciiJson).length <= DETAILS_MAX_BYTES
    },
    `details must serialize to at most ${DETAILS_MAX_BYTES} bytes`,
  ),
  occurredAt: z.string().datetime({ offset: true }).optional(),
})

export const listWatcherEventsInputSchema = z.object({
  runId: text200.optional(),
  kind: watcherEventKindSchema.optional(),
  agentId: z.string().uuid().optional(),
  hotkey: z.string().trim().min(1).max(128).optional(),
  dedupeKey: text200.optional(),
  githubRepo: githubRepo.optional(),
  prNumber: positiveInt.optional(),
  issueNumber: positiveInt.optional(),
  jobId: text200.optional(),
  since: z.string().datetime({ offset: true }).optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const watcherEventSchema = z.object({
  seq: z.number().int(),
  event_id: z.string().uuid(),
  run_id: z.string(),
  kind: watcherEventKindSchema,
  summary: z.string().nullable(),
  agent_id: z.string().uuid().nullable(),
  hotkey: z.string().nullable(),
  github_repo: z.string().nullable(),
  pr_number: z.number().int().nullable(),
  issue_number: z.number().int().nullable(),
  job_id: z.string().nullable(),
  external_url: z.string().nullable(),
  dedupe_key: z.string().nullable(),
  details: z.record(z.string(), z.unknown()).nullable(),
  actor: z.string(),
  client_name: z.string().nullable(),
  occurred_at: z.string().nullable(),
  recorded_at: z.string(),
  redacted_at: z.string().nullable().default(null),
})

export const watcherEventRecordResponseSchema = z.object({
  created: z.boolean(),
  event: watcherEventSchema,
})

export const watcherEventPageSchema = z.object({
  total: z.number().int().nonnegative(),
  limit: z.number().int(),
  offset: z.number().int(),
  has_more: z.boolean(),
  counts_by_kind: z.record(z.string(), z.number().int()),
  events: z.array(watcherEventSchema),
  self_reported: z.literal(true),
})

// Public projections, exactly what any miner can read from dittobench.ai.
// Only the fields the helpers rely on are validated; the rest pass through
// because the whole payload is already public.
export const publicMinerProfileSchema = z.looseObject({
  miner_hotkey: z.string(),
  submissions: z.array(z.looseObject({
    agent_id: z.string(),
    name: z.string(),
    version: z.number().int().nullable().optional(),
    status: z.string(),
    created_at: z.string(),
  })),
})

export const publicAgentSummarySchema = z.looseObject({
  agent_id: z.string(),
  miner_hotkey: z.string(),
  status: z.string(),
})

export const minerStatusBriefInputSchema = z.object({
  hotkey: z.string().trim().min(1).max(128),
  limit: z.number().int().min(1).max(10).default(5),
})

export const MINER_REPLY_CHANNELS = ['discord', 'discord_dm', 'github', 'email'] as const

export const prepareMinerReplyInputSchema = z.object({
  hotkey: z.string().trim().min(1).max(128),
  channel: z.enum(MINER_REPLY_CHANNELS),
  draft: z.string().trim().min(1).max(8000),
})

export const prepareGithubIssueInputSchema = z.object({
  repo: githubRepo.default(DEFAULT_GITHUB_REPO),
  title: z.string().trim().min(8).max(256),
  summary: z.string().trim().min(1).max(8000),
  evidence: z.array(z.string().trim().min(1).max(1000)).max(20).default([]),
  expected: z.string().trim().min(1).max(2000).optional(),
  actual: z.string().trim().min(1).max(2000).optional(),
  agentIds: z.array(z.string().uuid()).max(20).default([]),
  labels: z.array(z.string().trim().min(1).max(50)).max(10).default([]),
  dedupeKey: text200,
  runId: text200.optional(),
})

// Exactly one of hotkey or githubUserId. A flat object, not a union, keeps the
// published JSON Schema importable by every MCP client.
const reviewerSchema = z.object({
  hotkey: z.string().trim().min(1).max(128).optional(),
  githubUserId: z.number().int().positive().max(Number.MAX_SAFE_INTEGER).optional(),
}).refine(
  (value) => (value.hotkey === undefined) !== (value.githubUserId === undefined),
  'Each reviewer needs exactly one of hotkey or githubUserId',
)

export const preparePrReviewRequestInputSchema = z.object({
  repo: githubRepo.default(DEFAULT_GITHUB_REPO),
  prNumber: positiveInt,
  prAuthorGithubUserId: z.number().int().positive().max(Number.MAX_SAFE_INTEGER).optional(),
  reviewers: z.array(reviewerSchema).min(1).max(10),
  note: z.string().trim().min(1).max(2000).optional(),
})

// Catalog-facing input shapes. The full catalog is loaded into model context
// before any call, so these publish plain types with format hints instead of
// zod's uuid/datetime/URL regexes; each service function re-parses its input
// with the strict schema above before any Platform request.
const uuidHint = () => z.string().meta({ format: 'uuid' })
const dateTimeHint = () => z.string().meta({ format: 'date-time' })

export const recordWatcherEventCatalogInput = {
  eventId: uuidHint().optional(),
  runId: z.string(),
  kind: watcherEventKindSchema,
  summary: z.string(),
  agentId: uuidHint().optional(),
  hotkey: z.string().optional(),
  githubRepo: z.string().optional(),
  prNumber: z.number().int().optional(),
  issueNumber: z.number().int().optional(),
  jobId: z.string().optional(),
  externalUrl: z.string().optional(),
  dedupeKey: z.string().optional(),
  details: z.record(z.string(), z.unknown()).optional(),
  occurredAt: dateTimeHint().optional(),
}

export const listWatcherEventsCatalogInput = {
  runId: z.string().optional(),
  kind: watcherEventKindSchema.optional(),
  agentId: uuidHint().optional(),
  hotkey: z.string().optional(),
  dedupeKey: z.string().optional(),
  githubRepo: z.string().optional(),
  prNumber: z.number().int().optional(),
  issueNumber: z.number().int().optional(),
  jobId: z.string().optional(),
  since: dateTimeHint().optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
}

export const prepareGithubIssueCatalogInput = {
  repo: z.string().optional(),
  title: z.string(),
  summary: z.string(),
  evidence: z.array(z.string()).max(20).optional(),
  expected: z.string().optional(),
  actual: z.string().optional(),
  agentIds: z.array(uuidHint()).max(20).optional(),
  labels: z.array(z.string()).max(10).optional(),
  dedupeKey: z.string(),
  runId: z.string().optional(),
}

export const preparePrReviewRequestCatalogInput = {
  repo: z.string().optional(),
  prNumber: z.number().int(),
  prAuthorGithubUserId: z.number().int().optional(),
  reviewers: z.array(z.object({
    hotkey: z.string().optional(),
    githubUserId: z.number().int().optional(),
  })).min(1).max(10),
  note: z.string().optional(),
}
