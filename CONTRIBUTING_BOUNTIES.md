# DittoBench Contributor Guide: Build Bounties

Welcome to the DittoBench build-bounty system. This guide enables you to find, claim, and complete scoped technical tasks without requiring access to internal Jira boards or private communications.

## 1. Identity and Legal Setup
Before claiming any bounty, you must complete the identity verification and Contributor License Agreement (CLA) process.
- **Reference:** See issues #2871 and #2872 for the current identity provider and legal workflow.
- **Requirement:** Your GitHub account must be linked to your verified identity to receive payments.

## 2. Finding and Claiming Work
All active work is tracked on the [Bounty Board](./docs/bounties/BOARD_NAVIGATION.md).
- **Available Slots:** Look for issues with the `bounty:available` label.
- **Paid Claiming:** Claiming a bounty requires a small commitment fee (refer to #2942). This fee ensures intent and prevents "squatting" on tasks.
- **The Slot:** Once a claim is processed by the Platform, the GitHub issue will be updated with a comment confirming your slot. 
    - *Note:* GitHub labels are mirrors of the Platform state; they do not grant slots themselves.

## 3. Development and Submission
- **Exact-Commit Submission:** You must submit your work by referencing a specific Git commit hash. This ensures the review is performed against an immutable version of your code.
- **Delivery Window:** The default window is **five (5) days** from the moment the claim is confirmed.
- **Submission Format:** Submit via a Pull Request (PR) linked to the Bounty Issue. The PR title must include the Bounty ID.

## 4. Review and Revisions
- **Review Window:** The team has **seven (7) days** to provide feedback or acceptance.
- **Attempt Cap:** Each claim allows for up to **three (3) attempts** (rounds of revisions) within the delivery window.
- **Retention of Slot:** Your slot is held during the active review period. If a slot expires, it does not automatically renew; it only reopens via explicit team action.

## 5. Outcomes and Payments
- **Success:** Upon acceptance, you receive the **Reward Pool + your original Fee**.
- **Unsuccessful/Missed:** If the 3-attempt cap is reached or the deadline is missed, the **Fee is retained** by the system.
- **System Faults:** If a bounty is cancelled by the team or a system error occurs, your **Fee is refunded**.
- **Payment:** Payments are processed via Algora.io / Opire in USDC or Stripe/PayPal as configured in your identity profile.

## 6. Appeals
If you believe a review outcome or fee retention was handled incorrectly, follow the appeal process documented in #2046.
