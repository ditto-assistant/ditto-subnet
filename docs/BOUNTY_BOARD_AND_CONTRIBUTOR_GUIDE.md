# Contributing to a Ditto build bounty

> **Design preview.** [The v1 plan][plan] covers scoped builds. A backlog issue
> is no evidence of funding. Rehearse without live funds until operators authorize
> a paid pilot. Documentation work, unsolicited proposals and retroactive rewards
> are outside v1. Opening or merging a PR does not earn an award.

[DittoBench](https://dittobench.ai) is the intended board host. Check
[implementation progress][build] before looking for a claim flow. If the board,
signed terms or pilot authorization are missing, stop before paying.
Platform records determine who holds a slot. GitHub mirrors those records.
A `/claim` comment, label, assignment or Discord message cannot reserve work,
change a payee or authorize payment.

## From an open slot to a decision

1. **Check the offer.** Match the board's bounty ID, round and signed revision
   to the public issue. Read the interfaces, dependencies, required evidence,
   reviewer, fee, fixed alpha pool and delivery window. The pool may be shared.
   If the issue disagrees with Platform, ask for a correction before claiming.
2. **Verify your identity.** Follow the [GitHub and hotkey linking and CLA flow][identity].
   Link a chain-owned hotkey and sign the applicable contributor license agreement.
   You do not need an SN118 UID. Check the recorded payee before signing.
3. **Claim under the published terms.** In an authorized round, verify the
   revision and fee in the signed claim flow. Each verified contributor/payee
   gets at most one of three attempts per round. Save the receipt, claim ID
   and individual deadline (default five days). A pending payment is not a slot.
   If a receipt is unmatched or the last slot disappears, request reconciliation
   with the receipt reference before retrying.
4. **Submit before your deadline.** Record the full commit SHA in Platform
   with the PR link and evidence for each criterion. Check the recorded SHA
   and submission time. A moving branch or a later push cannot replace that SHA.
   Submit a revision only after a recorded reviewer request with a new deadline.
5. **Follow review.** Timely submissions hold their slots. The default review
   target is seven days. Reviewer delay cannot forfeit your fee. Check the
   decision for reasons, attribution and any split across code or derived ideas.
   To contest it, follow the published appeal path with the claim ID, revision,
   submitted SHA, disputed criterion and supporting evidence.

## Board and GitHub Project views

Suggested filters for a public mirror of [the board specification][board].
Use Platform for the current record if a view is missing or stale.

| View | What to check | Next action |
| --- | --- | --- |
| Available | Open attempts, round and terms | Verify the revision before claiming |
| Pending or blocked | Receipt status or blocker | Report the reference and blocker without secrets |
| Claimed or held | Personal deadline or submitted SHA | Submit on time or follow review |
| Expired | Missed deadline | Only the team can explicitly reopen a slot. No automatic renewal or recycling |
| Overdue | Review target passed | Follow up with the named reviewer using the submission record |
| Decided | Reasons, attribution and appeal status | Check award and refund separately |

## Read the settlement record

| Outcome | Award | Entry fee |
| --- | --- | --- |
| Closed unpaid after a missed deadline or unsuccessful attempt | None | Retained |
| Team accepts work or ideas, including a partial contribution | Earned share | Full refund due |
| Team cancellation or system fault preventing a valid claim or submission | No award implied | Full refund due |

For example, if a contributor earns 30 alpha from a shared pool and paid
2 alpha to enter, the record should show **30 earned and 2 refundable**.
Neither amount is confirmed paid until its transfer is verified.

Operators manually approve and execute transfers to the recorded payee.
Check the receipt for each obligation before treating it as paid or refunded.
Report an uncertain transfer for reconciliation. Track merge, deployment and
production adoption independently through public updates.

## Public issue template for maintainers

Copy this into the public issue. Keep the full specification accessible
without Jira or a DM. Include only public evidence and safe adoption updates.

```markdown
## [Build bounty] <deliverable>
- DittoBench record / bounty ID / round / activation status:
- Policy link / signed revision permalink / reviewer:
- Scope, exclusions, public interfaces and dependencies:
- Acceptance criteria and reproducible evidence for each:
- Fixed pool (alpha) / fee (alpha) / attempts (3) / available slots:
- Delivery window / review target / appeal route:
- Claim and submission instructions / public status and receipt links:
- GitHub issue / Jira backlink (link back from Jira too):
- Adoption updates (merge, deployment, production use):
```

[plan]: https://github.com/ditto-assistant/ditto-subnet/issues/2054
[board]: https://github.com/ditto-assistant/ditto-subnet/issues/2047
[build]: https://github.com/ditto-assistant/ditto-subnet/issues/2942
[identity]: https://github.com/ditto-assistant/ditto-subnet/pull/2889
