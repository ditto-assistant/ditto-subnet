"""record each validator's Cathedral verifier state from its heartbeat

The nullable JSONB column keeps every pre-v38 validator as NULL. It stores
the heartbeat's ``cathedral_verifier`` block (protocol 38: mode, verified and
rejected counts, last bundle) so Platform can gate the Cathedral eval cutover
on every recently-live weight setter running the verifier in ``enforce``
(docs/design/cathedral-eval-offload.md §8). ``validator_heartbeats`` is hot,
so the metadata-only add/drop uses the bounded-lock migration helpers.
"""

from collections.abc import Sequence

from ditto.db.migration_lock import safe_add_column, safe_drop_column

revision: str = "d81f3a6c2e95"
down_revision: str | Sequence[str] | None = "c7a4e19d2b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    safe_add_column("validator_heartbeats", "cathedral_verifier", "JSONB")


def downgrade() -> None:
    safe_drop_column("validator_heartbeats", "cathedral_verifier")
