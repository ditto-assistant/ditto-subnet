import { describe, expect, it } from 'vitest'
import { scanPublicText } from './public-text-guard'

const MINER = '5FKbkmKbJHTgsELVPigLJqbmovaviDN7dHZzX7UJ6xoqG4fx'
const OTHER = '5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY'

const rules = (findings: Array<{ rule: string }>) => findings.map((finding) => finding.rule)

describe('scanPublicText', () => {
  it('passes a plain public-status reply', () => {
    const scan = scanPublicText(
      `Your agent for ${MINER} is under review (review_conclusion: pending). Scores 2/3 so far.`,
      'miner',
      [MINER],
    )
    expect(scan).toEqual({ blockers: [], warnings: [] })
  })

  it('blocks credentials, bearer values and presigned URLs for every audience', () => {
    const text = [
      'token ghp_abcdefghijklmnopqrstuvwxyz0123456789',
      'Authorization: Bearer abcdefghijklmnopqrstuvwxyz.0123456789',
      'https://bucket.s3.amazonaws.com/a.tar.gz?X-Amz-Signature=deadbeef&X-Amz-Expires=300',
      '-----BEGIN OPENSSH PRIVATE KEY-----',
    ].join('\n')
    for (const audience of ['miner', 'public_repo'] as const) {
      const scan = scanPublicText(text, audience)
      expect(rules(scan.blockers)).toEqual(expect.arrayContaining(['credential', 'bearer_header', 'signed_url']))
      // The finding never echoes the secret itself.
      expect(JSON.stringify(scan)).not.toContain('abcdefghijklmnopqrstuvwxyz0123456789')
    }
  })

  it('blocks another miner\'s address in a reply but only warns in an issue', () => {
    const reply = scanPublicText(`Compare with ${OTHER}.`, 'miner', [MINER])
    expect(rules(reply.blockers)).toEqual(['other_ss58_address'])
    const issue = scanPublicText(`Affected hotkey ${OTHER}.`, 'public_repo')
    expect(rules(issue.blockers)).toEqual([])
    expect(rules(issue.warnings)).toEqual(['other_ss58_address'])
  })

  it('warns on emails, seeds, private-review vocabulary and promises', () => {
    const scan = scanPublicText(
      'Ping ops@example.com. Seed 12345678901234567890 failed the answer key check. ' +
        "We'll refund your upload fee and we will reinstate the agent.",
      'miner',
      [MINER],
    )
    expect(scan.blockers).toEqual([])
    expect(rules(scan.warnings)).toEqual(expect.arrayContaining([
      'email_address', 'possible_dataset_seed', 'private_review_vocabulary', 'commitment',
    ]))
    expect(scan.warnings.filter((finding) => finding.rule === 'commitment')).toHaveLength(2)
  })

  it('does not read Discord mention snowflakes or message links as seeds', () => {
    const scan = scanPublicText(
      'Thanks <@123456789012345678>, see <#987654321098765432>, ' +
        'https://discord.com/channels/123456789012345678/234567890123456789/345678901234567890, and ' +
        'https://discord.com/channels/@me/234567890123456789/345678901234567890.',
      'miner',
      [MINER],
    )
    expect(scan).toEqual({ blockers: [], warnings: [] })

    const pathSeed = scanPublicText(
      'Archive /data/seeds/123456789012345678.tar was referenced.',
      'miner',
      [MINER],
    )
    expect(rules(pathSeed.warnings)).toEqual(['possible_dataset_seed'])
  })

  it('flags a 16-20 digit seed followed by sentence punctuation while ignoring decimal fractions', () => {
    const period = scanPublicText('Seed 12345678901234567890.', 'miner', [MINER])
    expect(rules(period.warnings)).toEqual(['possible_dataset_seed'])

    const decimals = scanPublicText(
      'Score delta 12345678901234567890.5 and 0.12345678901234567890.',
      'miner',
      [MINER],
    )
    expect(decimals).toEqual({ blockers: [], warnings: [] })
  })
})
