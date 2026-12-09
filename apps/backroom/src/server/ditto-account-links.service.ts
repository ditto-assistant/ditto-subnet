import '@tanstack/react-start/server-only'
import {
  dittoAccountLinksInputSchema,
  dittoAccountLinksResponseSchema,
} from '../lib/ditto-account-links.schemas'
import { platformAdminRequest } from './ditto.server'

export async function fetchDittoAccountLinks(raw: unknown) {
  const input = dittoAccountLinksInputSchema.parse(raw ?? {})
  const params = new URLSearchParams()
  if (input.hotkey) params.set('hotkey', input.hotkey)
  if (input.coldkey) params.set('coldkey', input.coldkey)
  if (input.dittoUserId) params.set('ditto_user_id', input.dittoUserId)
  if (input.limit !== undefined) params.set('limit', String(input.limit))
  const query = params.toString()
  const path = query
    ? `/api/v1/admin/ditto-account-links?${query}`
    : '/api/v1/admin/ditto-account-links'
  return dittoAccountLinksResponseSchema.parse(await platformAdminRequest(path))
}
