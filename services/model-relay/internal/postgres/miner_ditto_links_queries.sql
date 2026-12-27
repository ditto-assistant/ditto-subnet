-- Miner ↔ Ditto account links (apps/platform migrations 7a2c91d4e5f0 + e8c4f1a2b930).
-- Read-only here: the Platform owns linking; the relay resolves the active
-- consenting Ditto account for an agent's hotkey, falling back to a direct
-- coldkey link when the hotkey has a recorded payment coldkey.
-- No lock: the row is advisory attribution, never a budget gate.

-- name: GetActiveMinerDittoLinkForAgent :one
SELECT
    a.miner_hotkey,
    COALESCE(hl.ditto_user_id, cl.ditto_user_id)::text AS ditto_user_id,
    COALESCE(hl.ditto_email, cl.ditto_email) AS ditto_email,
    COALESCE(hl.linked_via, cl.linked_via)::text AS linked_via,
    COALESCE(hl.credits_spend_enabled, cl.credits_spend_enabled, false)::boolean AS credits_spend_enabled
FROM agents a
LEFT JOIN evaluation_payments ep
    ON ep.agent_id = a.agent_id
LEFT JOIN miner_ditto_links hl
    ON hl.miner_hotkey = a.miner_hotkey
   AND hl.revoked_at IS NULL
   AND (
       hl.miner_coldkey IS NULL
       OR ep.miner_coldkey IS NULL
       OR hl.miner_coldkey = ep.miner_coldkey
   )
LEFT JOIN coldkey_ditto_links cl
    ON cl.miner_coldkey = ep.miner_coldkey
   AND cl.revoked_at IS NULL
   AND hl.miner_hotkey IS NULL
WHERE a.agent_id = sqlc.arg(agent_id)::uuid
  AND (hl.ditto_user_id IS NOT NULL OR cl.ditto_user_id IS NOT NULL);

-- name: GetMinerSeedBillingSettings :one
SELECT ditto_user_id, per_run_cap_microusd, daily_cap_microusd
FROM miner_seed_billing_settings
WHERE ditto_user_id = sqlc.arg(ditto_user_id)::text;
