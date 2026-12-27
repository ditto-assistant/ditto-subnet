import {
  getSubmissionFeeBuybackInputSchema,
  recordSubmissionFeeBuybackReceiptInputSchema,
  setSubmissionFeeBuybackInputSchema,
  submissionFeeBuybackControlSchema,
  submissionFeeBuybackReceiptSchema,
  submissionFeeBuybackSweepPreviewSchema,
} from '../lib/submission-fee-buyback.schemas'
import { platformAdminRequest } from './ditto.server'

const BASE_PATH = '/api/v1/admin/submission-fee-buyback'

export async function fetchSubmissionFeeBuyback(rawInput?: unknown) {
  const input = getSubmissionFeeBuybackInputSchema.parse(rawInput ?? {})
  const params = new URLSearchParams({
    history_limit: String(input.historyLimit),
    receipt_limit: String(input.receiptLimit),
  })
  const payload = await platformAdminRequest(`${BASE_PATH}?${params.toString()}`)
  return submissionFeeBuybackControlSchema.parse(payload)
}

export async function updateSubmissionFeeBuyback(actor: string, rawInput: unknown) {
  const input = setSubmissionFeeBuybackInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(BASE_PATH, {
    method: 'POST',
    actor,
    body: {
      expected_revision: input.expectedRevision,
      policy: {
        mode: input.policy.mode,
        buyback_burn_bps: input.policy.buyback_burn_bps,
        burn_action: input.policy.burn_action,
        include_readmissions: input.policy.include_readmissions,
        min_sweep_rao: input.policy.min_sweep_rao,
        max_sweep_rao: input.policy.max_sweep_rao,
        max_slippage_bps: input.policy.max_slippage_bps,
        sweep_cadence_hours: input.policy.sweep_cadence_hours,
        target_netuid: input.policy.target_netuid,
      },
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return submissionFeeBuybackControlSchema.parse(payload)
}

export async function fetchSubmissionFeeBuybackSweepPreview() {
  const payload = await platformAdminRequest(`${BASE_PATH}/preview`)
  return submissionFeeBuybackSweepPreviewSchema.parse(payload)
}

export async function submitSubmissionFeeBuybackReceipt(
  actor: string,
  rawInput: unknown,
) {
  const input = recordSubmissionFeeBuybackReceiptInputSchema.parse(rawInput)
  const payload = await platformAdminRequest(`${BASE_PATH}/receipts`, {
    method: 'POST',
    actor,
    body: {
      burn_action: input.burnAction,
      target_netuid: input.targetNetuid,
      tao_spent_rao: input.taoSpentRao,
      alpha_burned_rao: input.alphaBurnedRao,
      block_number: input.blockNumber,
      block_hash: input.blockHash,
      extrinsic_index: input.extrinsicIndex,
      extrinsic_hash: input.extrinsicHash,
      executor_coldkey: input.executorColdkey,
      note: input.note,
      actor,
      confirmation: input.confirmation,
    },
  })
  return submissionFeeBuybackReceiptSchema.parse(payload)
}
