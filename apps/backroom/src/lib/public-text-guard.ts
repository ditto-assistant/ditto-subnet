// Preflight for text an automated watcher is about to publish outside Backroom:
// a Discord reply, a GitHub issue on a public repository, a PR comment.
//
// It is a guard rail, not a proof of safety. Blockers are patterns that should
// never leave Backroom (credentials, signed URLs, another miner's identity in a
// reply). Warnings are patterns a human or the watcher should look at before
// posting (emails, long numeric seeds, private-review vocabulary, promises of
// money or rulings). An empty result means none of these patterns matched.

export type PublicTextFinding = {
  rule: string
  detail: string
  /** The match with its middle masked, so the finding itself leaks nothing. */
  excerpt: string
}

export type PublicTextAudience = 'miner' | 'public_repo'

export type PublicTextScan = {
  blockers: PublicTextFinding[]
  warnings: PublicTextFinding[]
}

type Rule = {
  rule: string
  detail: string
  pattern: RegExp
  /** Blocker for these audiences; warning for the rest. */
  blocks: ReadonlyArray<PublicTextAudience>
}

const ALL: ReadonlyArray<PublicTextAudience> = ['miner', 'public_repo']

const RULES: ReadonlyArray<Rule> = [
  {
    rule: 'credential',
    detail: 'Looks like an API key, token or private key.',
    pattern:
      /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|ditto_agent_[A-Za-z0-9_-]{8,}|hip_[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})|-----BEGIN [A-Z ]*PRIVATE KEY-----/g,
    blocks: ALL,
  },
  {
    rule: 'bearer_header',
    detail: 'An Authorization bearer value.',
    pattern: /\bBearer\s+[A-Za-z0-9._~+/=-]{20,}/g,
    blocks: ALL,
  },
  {
    rule: 'signed_url',
    detail: 'A presigned object URL grants access to whoever holds it.',
    pattern: /https?:\/\/\S*?[?&](?:X-Amz-Signature|X-Amz-Credential|X-Goog-Signature|X-Goog-Credential|Signature|sig|token|access_token)=\S+/gi,
    blocks: ALL,
  },
  {
    rule: 'private_network_address',
    detail: 'An internal network address.',
    pattern: /\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b/g,
    blocks: [],
  },
  {
    rule: 'email_address',
    detail: 'An email address; staff and miner emails are personal data.',
    pattern: /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g,
    blocks: [],
  },
  {
    rule: 'possible_dataset_seed',
    detail: 'A long decimal number; pending confirmation and probe seeds must stay private.',
    // Discord mention snowflakes (<@id>, <@!id>, <@&id>, <#id>) and message-link
    // path segments (/channels/<guild|@me>/<channel>/<message>) are excluded.
    pattern: /(?<![\w.@#!&]|\/channels(?:\/(?:@me|\d+)){0,2}\/)\d{16,20}(?![\w]|\.\d)/g,
    blocks: [],
  },
  {
    rule: 'private_review_vocabulary',
    detail: 'Mentions private review evidence; quote only public reasons.',
    pattern: /\b(?:answer key|gold answers?|probe seed|confirmation seed|private dataset|frontier audit case|copy[- ]court evidence|quarantine evidence|source excerpt|honeytoken)s?\b/gi,
    blocks: [],
  },
]

const COMMITMENT = /\b(?:we|i|ditto)(?:'ll| will| are going to| guarantee)\s+(?:\w+\s+){0,3}?(?:refund|reimburse|credit|pay|payout|airdrop|reinstate|release|unban|clear|approve|merge|restore)\w*/gi

// SS58 (Substrate) addresses: base58, a leading 5 on the generic prefix.
const SS58 = /(?<![1-9A-HJ-NP-Za-km-z])5[1-9A-HJ-NP-Za-km-z]{46,47}(?![1-9A-HJ-NP-Za-km-z])/g

function mask(value: string) {
  if (value.length <= 10) return `${value.slice(0, 2)}…`
  return `${value.slice(0, 6)}…${value.slice(-4)}`
}

function matches(text: string, pattern: RegExp) {
  return [...text.matchAll(new RegExp(pattern.source, pattern.flags))].map((match) => match[0])
}

/**
 * Scan text bound for a public surface. `allowedSs58` lists the addresses the
 * text may name (the miner being answered); any other SS58 address in a miner
 * reply blocks, and warns in a public-repo issue.
 */
export function scanPublicText(
  text: string,
  audience: PublicTextAudience,
  allowedSs58: ReadonlyArray<string> = [],
): PublicTextScan {
  const blockers: PublicTextFinding[] = []
  const warnings: PublicTextFinding[] = []
  const seen = new Set<string>()
  const push = (finding: PublicTextFinding, blocking: boolean) => {
    const key = `${finding.rule}:${finding.excerpt}`
    if (seen.has(key)) return
    seen.add(key)
    ;(blocking ? blockers : warnings).push(finding)
  }

  for (const rule of RULES) {
    for (const match of matches(text, rule.pattern)) {
      push({ rule: rule.rule, detail: rule.detail, excerpt: mask(match) }, rule.blocks.includes(audience))
    }
  }
  const allowed = new Set(allowedSs58)
  for (const match of matches(text, SS58)) {
    if (allowed.has(match)) continue
    push({
      rule: 'other_ss58_address',
      detail: audience === 'miner'
        ? 'Names a hotkey or coldkey other than the miner being answered.'
        : 'Names a hotkey or coldkey; confirm it is already public (leaderboard) before filing.',
      excerpt: mask(match),
    }, audience === 'miner')
  }
  for (const match of matches(text, COMMITMENT)) {
    push({
      rule: 'commitment',
      detail: 'Promises money, a ruling or a merge; only an operator can commit to that.',
      excerpt: match.length > 80 ? `${match.slice(0, 77)}…` : match,
    }, false)
  }
  return { blockers, warnings }
}
