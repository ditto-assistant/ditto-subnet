"""Reserve the built-in generator frontier oracle's identity in ``agents``.

Revision ID: 5b0e7c2d91fa
Revises: c17d9e4b6a20
Create Date: 2026-12-24

The oracle leases tickets under one reserved ``agents`` row, which Platform
creates at its first lease (``ditto.db.builtin_oracle``). The constraint keeps
that row out of every scored, ranked or screened path for good. No existing row
can hold the reserved hotkey, which is not an SS58 address, and ``agents`` is
small (tens of thousands of rows), so checking them takes well under a second.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "5b0e7c2d91fa"
down_revision: str | Sequence[str] | None = "c17d9e4b6a20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_check_constraint(
        "agents_builtin_oracle_check",
        "agents",
        "miner_hotkey <> 'ditto:builtin:generator-frontier-oracle' "
        "OR (status = 'rejected' AND name = 'generator-frontier-oracle' "
        "AND screened_image_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("agents_builtin_oracle_check", "agents", type_="check")
