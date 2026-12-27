---
name: Build bounty (maintainers only)
about: Public spec for a build bounty an operator will publish on Platform
title: "[Build bounty] <deliverable>"
labels: bounty
---

<!--
No bounty is open yet. Don't start work expecting a reward from this issue.
When one opens, it will be listed at https://dittobench.ai/bounties.

Maintainers: this issue is a public copy of the terms. The signed revision that
an operator publishes through Backroom (docs/bounty-operations.md) is what
counts. Leave out Jira content, private source and meeting notes.
-->

## Status

**Not open.** No bounty has been published for this issue, so it can't be claimed.

<!-- After publishing, replace the line above with:
Open for claims: https://dittobench.ai/bounties, revision <n>, spec digest <sha256>
Funding: rehearsal (fees and payouts are simulated, nothing moves) or live
-->

## Scope

<!-- What to build, and what is out of scope. -->

## Public interfaces it may change

## Acceptance evidence

<!-- Objective checks the reviewer can repeat, one per line. -->

- [ ]

## Dependencies

<!-- Issues that must land first, as owner/repo#issue, or "None". -->

## Terms

| Term | Value |
| --- | --- |
| Reviewer (GitHub login) | |
| Payout asset (`payout_asset`) | `alpha` or `ditto_credits` |
| Reward pool | SN118 alpha, or Ditto credits for `ditto_credits` |
| Entry fee | SN118 alpha for either payout asset |
| Fee escrow coldkey and hotkey | |
| Paid slots per round | 3 |
| Unpaid hold | 30 minutes |
| Delivery deadline | 5 days after the fee is confirmed |
| Review target | 7 days after each submission |

The reward pool is a maximum that accepted claims share. It is not a promised
amount. The entry fee is refunded if the work is accepted or an operator cancels
the slot. It is kept if the work is rejected, withdrawn or late.

## How to claim

Follow the [contributor guide](https://github.com/ditto-assistant/ditto-subnet/blob/main/docs/bounty-guide.md).
Only a signed `ditto bounty claim` holds a slot. Comments, labels, assignments
and pull requests do not. For a `ditto_credits` payout, link your coldkey or
hotkey to a Ditto account; the award waits until you do.

Ask questions about the bounty in the comments below.
