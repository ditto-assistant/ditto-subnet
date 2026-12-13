import { z } from 'zod'

export const dittoAccountLinksInputSchema = z.object({
  hotkey: z.string().trim().min(1).max(128).optional(),
  coldkey: z.string().trim().min(1).max(128).optional(),
  dittoUserId: z.string().trim().min(1).max(128).optional(),
  limit: z.number().int().min(1).max(100).optional(),
})

export const dittoLinkConfigStatusSchema = z.object({
  enabled: z.boolean(),
  issuer: z.string(),
  redirect_url: z.string(),
  return_url: z.string(),
  allow_spend_scope: z.boolean(),
  client_id_configured: z.boolean(),
  client_secret_configured: z.boolean(),
  callback_challenge_configured: z.boolean(),
})

export const dittoLinkCountsSchema = z.object({
  miner_hotkey_links_active: z.number().int().min(0),
  coldkey_links_active: z.number().int().min(0),
  credits_spend_enabled_count: z.number().int().min(0),
  pending_attempts: z.number().int().min(0),
})

export const adminMinerDittoLinkRowSchema = z.object({
  miner_hotkey: z.string(),
  ditto_user_id: z.string(),
  granted_scopes: z.array(z.string()),
  credits_spend_enabled: z.boolean(),
  bound_coldkey: z.string().nullable(),
  linked_via: z.enum(['dashboard', 'cli']),
  linked_at: z.string(),
  updated_at: z.string(),
})

export const adminColdkeyDittoLinkRowSchema = z.object({
  miner_coldkey: z.string(),
  ditto_user_id: z.string(),
  granted_scopes: z.array(z.string()),
  credits_spend_enabled: z.boolean(),
  linked_via: z.enum(['dashboard', 'cli']),
  linked_at: z.string(),
  updated_at: z.string(),
})

export const dittoAccountLinksResponseSchema = z.object({
  config: dittoLinkConfigStatusSchema,
  counts: dittoLinkCountsSchema,
  limit: z.number().int().min(1).max(100),
  miner_ditto_links: z.array(adminMinerDittoLinkRowSchema),
  coldkey_ditto_links: z.array(adminColdkeyDittoLinkRowSchema),
  miner_ditto_links_truncated: z.boolean().default(false),
  coldkey_ditto_links_truncated: z.boolean().default(false),
})
