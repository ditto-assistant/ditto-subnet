# DittoBench Bounty Board

The authoritative state of all bounties resides on the DittoBench Platform. This GitHub repository acts as the public interface for that state.

## How to Read the Board
Use the following GitHub Issue filters to track work:

| Label | Meaning |
| :--- | :--- |
| `bounty:available` | Open for new claims. |
| `bounty:pending` | Claim initiated, awaiting fee confirmation. |
| `bounty:claimed` | Slot occupied; work in progress. |
| `bounty:under-review` | Submission received; reviewer has 7 days. |
| `bounty:completed` | Award earned and payment confirmed. |
| `bounty:expired` | Deadline missed; slot will be reopened manually. |

## Querying Specific States
- **Overdue Reviews:** [View Issues](https://github.com/ditto-assistant/ditto-subnet/issues?q=is%3Aissue+label%3Abounty%3Aunder-review+sort%3Aupdated-asc) (Sorted by oldest update).
- **Blocked Claims:** Issues marked with `status:blocked` indicate a dependency (e.g., #2044) is not yet met.
- **Appeals:** Filter by the `type:appeal` label to see active disputes.

## Transparency
Every closed bounty will contain a final accounting comment showing:
1. **Exact-Commit Submission**
2. **Review Outcome/Attribution**
3. **Award/Refund Status**
4. **Payment Confirmation Hash**
