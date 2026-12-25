# Bounty Policy Summary (v1)

This document outlines the immutable terms for DittoBench scoped build bounties.

## 1. Slot Management
- **Duration:** 5 days for delivery, 7 days for review.
- **No Auto-Renewal:** Expired slots are not automatically returned to the pool. This prevents bot-sniping and allows the team to triage why a task was not completed.
- **Slot Retention:** Contributors keep their slot as long as they are within the 3-attempt limit and the review is ongoing.

## 2. Fee and Refund Logic
| Scenario | Fee Outcome | Reward Outcome |
| :--- | :--- | :--- |
| **Successful Completion** | Refunded to Contributor | Paid in Full |
| **Missed Deadline** | Retained by Platform | None |
| **Unsuccessful (3 attempts)** | Retained by Platform | None |
| **Team Cancellation** | Refunded to Contributor | None |
| **System/Platform Fault** | Refunded to Contributor | None |

## 3. Production Adoption
The "Earned Award" is triggered by the acceptance of the PR. However, **Merge**, **Deployment**, and **Production Adoption** are recorded as separate lifecycle events. A bounty is considered "Closed-Paid" once the payment is confirmed on-chain or via the payment processor, regardless of the deployment schedule.

## 4. Prohibitions
- No private Jira content may be mirrored here.
- No automated Jira sync is authorized; all GitHub updates must be triggered by Platform state changes to ensure authority.
