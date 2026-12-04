import { z } from 'zod'

const sha256Pattern = /^[0-9a-f]{64}$/
const ed25519SigPattern = /^[0-9a-f]{128}$/

export const firstSeenProofInputSchema = z
  .object({
    artifactId: z.string().uuid().optional(),
    sourceSha256: z.string().regex(sha256Pattern).optional(),
    treeSha256: z.string().regex(sha256Pattern).optional(),
    lane: z.enum(['agent', 'generator']).optional(),
    checkpointId: z.number().int().min(1).optional(),
    limit: z.number().int().min(1).max(100).optional(),
  })
  .refine(
    (input) =>
      [input.artifactId, input.sourceSha256, input.treeSha256].filter(Boolean)
        .length === 1,
    {
      message:
        'Supply exactly one of artifactId, sourceSha256, or treeSha256',
    },
  )

export const firstSeenCheckpointSchema = z.object({
  schema_version: z.number().int().min(1),
  checkpoint_id: z.number().int().min(1),
  tree_size: z.number().int().min(1),
  first_seq: z.number().int().min(1),
  last_seq: z.number().int().min(1),
  head_entry_hash: z.string().regex(sha256Pattern),
  merkle_root: z.string().regex(sha256Pattern),
  prev_checkpoint_hash: z.string().regex(sha256Pattern),
  checkpoint_hash: z.string().regex(sha256Pattern),
  published_at: z.string(),
  signer_key_id: z.string().regex(sha256Pattern),
  signature: z.string().regex(ed25519SigPattern),
  chain_anchor_tx: z.string().nullable(),
})

export const firstSeenLeafSchema = z.object({
  schema_version: z.number().int().min(1),
  seq: z.number().int().min(1),
  artifact_id: z.string().uuid(),
  lane: z.enum(['agent', 'generator']),
  source_sha256: z.string().regex(sha256Pattern),
  tree_sha256: z.string().regex(sha256Pattern).nullable(),
  owner_commitment: z.string().regex(sha256Pattern),
  uploaded_at: z.string(),
  prev_entry_hash: z.string().regex(sha256Pattern),
  entry_hash: z.string().regex(sha256Pattern),
  leaf_hash: z.string().regex(sha256Pattern),
  signer_key_id: z.string().regex(sha256Pattern),
  entry_signature: z.string().regex(ed25519SigPattern),
  backfilled: z.boolean().default(false),
})

export const firstSeenMerkleStepSchema = z.object({
  hash: z.string().regex(sha256Pattern),
  side: z.enum(['left', 'right']),
})

export const firstSeenInclusionProofSchema = z.object({
  leaf: firstSeenLeafSchema,
  checkpoint: firstSeenCheckpointSchema.nullable(),
  leaf_index: z.number().int().min(0),
  audit_path: z.array(firstSeenMerkleStepSchema),
  checkpoint_pending: z.boolean(),
  verified: z.boolean(),
})

export const firstSeenProofResponseSchema = z.object({
  enabled: z.boolean(),
  authority_enabled: z.boolean(),
  chain_anchor_enabled: z.boolean(),
  query_kind: z.enum(['artifact_id', 'source_sha256', 'tree_sha256']),
  query_value: z.string(),
  lane: z.enum(['agent', 'generator']).nullable(),
  signer_public_keys: z.array(z.string().regex(sha256Pattern)),
  first_seen: firstSeenInclusionProofSchema.nullable(),
  matches: z.array(firstSeenInclusionProofSchema),
  total_matches: z.number().int().min(0),
})
