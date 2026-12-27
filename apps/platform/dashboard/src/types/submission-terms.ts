// Wire shape for /public/submission-terms: only the fields the dashboard reads.
// Mirrors `apps/platform/ditto/api_models/submission_terms.py`.

export interface SubmissionTermsCompetition {
  competition: string;
  accepting: boolean;
  closed_reason: string | null;
  cooldown: { seconds: number; scope: "owner_coldkey" | "hotkey" };
  fee: { required: boolean; amount_rao: number; asset: string };
}

export interface SubmissionTermsPayload {
  competitions: SubmissionTermsCompetition[];
}
