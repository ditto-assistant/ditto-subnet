"""store the validator's optional score payout receipt (#2661)

Revision ID: 4d8b2f6a1c37
Revises: 4f9e2b6a8c15
Create Date: 2026-12-01

A score signature binds the agent, lease, run and composite, but not the miner
hotkey the score pays or the case count it scored. From heartbeat protocol 37 a
validator also signs a domain-separated payout receipt over those fields;
Platform verifies it at submit and serves it on each ledger proof so readers can
check the payout themselves.

The column is nullable with no default and no backfill. ``NULL`` means the
validator sent no receipt (older than protocol 37) or the row predates this
migration; nothing here reads or rewrites an existing row. ``scores`` is not a
hot table, but ``safe_add_column`` keeps the lock bounded by ``lock_timeout``
with retry, and a nullable undefaulted add is metadata-only.
"""

from collections.abc import Sequence

from ditto.db.migration_lock import safe_add_column, safe_drop_column

revision: str = "4d8b2f6a1c37"
down_revision: str | Sequence[str] | None = "4f9e2b6a8c15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    safe_add_column("scores", "payout_signature", "TEXT")


def downgrade() -> None:
    safe_drop_column("scores", "payout_signature")
