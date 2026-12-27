# Merged contributions in PoPI

A PoPI track for work merged into Ditto's repositories. You take a task Ditto
published, open a pull request, and once it has been merged and stood for a week
it can get a PoPI receipt.

**This track pays nothing today.** Its share of PoPI is 0, no task is published,
and no contributor agreement is published, so no contribution can qualify yet. The
[PoPI page](https://dittobench.ai/popi) shows what merged work would have received
at a pretend share. It is a preview, not paid, and nobody is owed those amounts.

**The rules and numbers below are pending owner confirmation** and may change.
Until the subnet owner confirms them, the server refuses to mint a receipt here or
to give the bucket a share.

## What counts

1. **A published task.** Tasks are listed on the PoPI page and at
   `GET /api/v1/public/popi/contributions/tasks`. A GitHub issue or label is not a
   task. There is no entry fee and no limit on slots, and one task can lead to one
   receipt.
2. **A pull request opened after the task was published**, by the person who will be
   paid. Other pull requests are welcome, but they never count here.
3. **A merge** into the default branch of an allowed repository. Today that is
   `ditto-assistant/ditto-subnet`.
4. **Seven days without a revert.** A revert at any later time also ends it.
5. **A verified GitHub link** for your hotkey, from `uv run ditto link-github`. The
   receipt goes to the hotkey and coldkey in that link. Nobody can type in another
   one. See [GitHub links](GITHUB-LINKS.md).
6. **A signature on the current contributor agreement**, from
   `uv run ditto cla sign`, once one is published.

Ditto staff, Backroom operators and hotkeys owned by the subnet owner are excluded.

## Register your hotkey

PoPI pays only hotkeys registered on SN118. While yours is not registered, its share
goes to the other registered PoPI miners, in every bucket. It is not held back and
is not paid later.

## Tiers and credits

Tiers use the same credits and taper as every other PoPI receipt: T1 is 1 credit, T2
is 3 and T3 is 8, and a credit shrinks from the day its receipt is created. For work
without a receipt, the preview counts from the end of the seven days, the earliest a
receipt could exist. The task names the highest tier it was published with. A maintainer or the council proposes the tier
with a reason.

One person can hold 12 active credits at a time. GitHub accounts and coldkeys that a
link or a receipt connects count as one person. Credits over the cap do not count
until older ones have shrunk.

## Your receipt

A new receipt shows as **Merged**. It becomes **Live** only when Ditto records the
date the change was released, because merged code can still be switched off. The
digest of the GitHub evidence is on the receipt and can never be changed. Every
mint, update and revocation is in the public receipt log on the PoPI page, with its
reason.

## Who approves

| Case | Approvals |
|---|---|
| Ditto's review cleared the exact commit that was merged | One person |
| Ditto's review is missing, incomplete, for an older commit, or found a High or worse problem | Two people |
| Any T3 | Two people |
| A tier above the task's published maximum | Two people |

Nobody can propose, approve, reject or mint their own work. That covers the author,
every co-author GitHub identifies, and anyone linked to the paid coldkey.

## Operator runbook

Everything is in Backroom: the **Merged contributions** page to read, and the MCP
tools to act.

**Before the first task.** With `set_popi_settings`, fill
`contribution_policy.operators` with each approver's Backroom login and numeric
GitHub account id. A login that is not listed cannot decide anything. Check
`staff_github_user_ids` too: GitHub hides private organisation membership, so the
list has to be complete.

| Step | Tool | Notes |
|---|---|---|
| Publish a task | `publish_popi_contribution_task` | Public. Terms cannot be edited, only closed. |
| Add a pull request | `register_popi_contribution` | Author and dates come from GitHub. |
| Verify it | `check_popi_contribution` | Run it again after the hold ends. An outage records nothing. |
| Propose, approve or reject | `decide_popi_contribution` | Needs the latest `check_id`. |
| Mint | `mint_popi_contribution` | Checks everything again first. |
| Add a write-up or release date | `update_popi_receipt` | The merge proof cannot be changed. |
| Undo | `revoke_popi_receipt` | For any track. The reason is public. |

Each check records blockers and flags. A blocker stops a receipt. A flag asks you to
look:

- `no_ditto_review`: two people must approve.
- `later_commits_undid_part`: later commits undid at least a fifth of the change
  without saying that they revert it.
- `later_changes_not_fully_compared`: some later changes could not be compared.
- `co_authors_not_all_identified`: a co-author has no GitHub account in the record,
  so the conflict check cannot see them. Ask before you approve.

Platform also checks every open contribution and every active receipt once a day. If
one was reverted, or lost a GitHub link or agreement, Backroom lists the reason under
`attention`, and a scheduled workflow opens one public issue for the owner that gives
only a count. It does the same when a daily check has not worked for 36 hours. **A
person decides what to do:** nothing is revoked and no payout changes by itself.
Rejecting the work or revoking the receipt clears the alert.

If new evidence changes who is paid, what was merged, Ditto's verdict or the flags,
earlier approvals stop counting. A new proposal or a rejection does the same.

## What happens at a share of 0

The bucket is left out of the weight calculation, so the weights, burn and payouts
that validators receive are byte for byte what they were before it existed, even
with receipts in the ledger. A test compares them with output recorded before the
change. Validators read one finished weight map, so they need no update, now or when
the bucket gets a share.

Funding it is an owner decision, and takes all of these in one audited
`set_popi_settings` write:

- `contribution_policy.owner_confirmed` is true;
- the five shares sum to 10000, so another bucket gives up what this one gets;
- `contributionShareConfirmation` is `PAY CONTRIBUTION BUCKET <bps>`, as well as the
  usual `APPLY POPI <MODE>`.
