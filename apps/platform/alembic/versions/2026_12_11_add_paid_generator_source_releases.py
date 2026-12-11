"""Release paid generators' source too, not only pinned ones.

Revision ID: c5e1a9d3b742
Revises: a7c3d9e1f524
Create Date: 2026-12-11

A generator's source goes public after the embargo when it was paid (earned
generator weight in a ledger epoch) or pinned (held a dueling column); one
that was neither stays private. A paid-only row has no pinning season, so the
season fields become nullable and the row records why it exists
(``release_reason``), when the generator was first paid, and both candidate
release times. Existing rows are all pinned. ``generator_source_releases`` is
a small, cold table (one row per pinned generator): plain ALTERs are fine.

The notice clock: no source goes public less than ``embargo_hours`` after its
row (its public countdown) first existed, so ``release_at`` is never earlier
than ``created_at + embargo_hours`` (``notice_release_at``). An existing row
was created when its generator was first pinned, before that season closed,
so its notice clock never binds and its release is unchanged.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e1a9d3b742"
down_revision: str | Sequence[str] | None = "a7c3d9e1f524"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "generator_source_releases"
# The names the 2026-11-03 table was created with (the naming convention
# truncated them to 63 characters with a hash suffix).
_OLD_BENCH_FLOOR = "ck_generator_source_releases_generator_source_releases__2ae6"
_OLD_COUNTS = "ck_generator_source_releases_generator_source_releases__507b"

_PINNED_SHAPE = (
    "(release_reason = 'paid' AND first_season_id IS NULL "
    "AND last_season_id IS NULL AND bench_version IS NULL AND seasons = 0 "
    "AND first_paid_at IS NOT NULL) "
    "OR (release_reason = 'pinned' AND first_season_id IS NOT NULL "
    "AND last_season_id IS NOT NULL AND bench_version IS NOT NULL "
    "AND seasons >= 1) "
    "OR (release_reason = 'pinned_and_paid' AND first_season_id IS NOT NULL "
    "AND last_season_id IS NOT NULL AND bench_version IS NOT NULL "
    "AND seasons >= 1 AND first_paid_at IS NOT NULL)"
)


def upgrade() -> None:
    ts = sa.TIMESTAMP(timezone=True)
    op.add_column(
        TABLE,
        sa.Column("release_reason", sa.Text(), nullable=False, server_default="pinned"),
    )
    op.add_column(TABLE, sa.Column("first_paid_at", ts))
    op.add_column(TABLE, sa.Column("first_paid_round_index", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("pinned_release_at", ts))
    op.add_column(TABLE, sa.Column("paid_release_at", ts))
    op.add_column(TABLE, sa.Column("notice_release_at", ts))
    # Every existing row is pinned: its release_at was the pinned formula.
    op.execute(
        f"UPDATE {TABLE} SET pinned_release_at = release_at, "
        "notice_release_at = created_at + make_interval(hours => embargo_hours)"
    )
    for column, existing_type in (
        ("bench_version", sa.Integer()),
        ("first_season_id", sa.UUID()),
        ("last_season_id", sa.UUID()),
    ):
        op.alter_column(TABLE, column, existing_type=existing_type, nullable=True)
    op.drop_constraint(op.f(_OLD_BENCH_FLOOR), TABLE, type_="check")
    op.drop_constraint(op.f(_OLD_COUNTS), TABLE, type_="check")
    op.create_check_constraint(
        op.f("ck_generator_source_releases_bench_floor"),
        TABLE,
        "bench_version IS NULL OR bench_version >= 16",
    )
    op.create_check_constraint(
        op.f("ck_generator_source_releases_counts_check"),
        TABLE,
        "seasons >= 0 AND embargo_hours >= 0",
    )
    op.create_check_constraint(
        op.f("ck_generator_source_releases_reason_check"),
        TABLE,
        "release_reason IN ('pinned', 'paid', 'pinned_and_paid')",
    )
    op.create_check_constraint(
        op.f("ck_generator_source_releases_reason_shape"), TABLE, _PINNED_SHAPE
    )
    op.create_check_constraint(
        op.f("ck_generator_source_releases_paid_round_check"),
        TABLE,
        "first_paid_round_index IS NULL OR first_paid_round_index >= 0",
    )


def downgrade() -> None:
    # Paid-only rows cannot exist under the pinned-only schema.
    op.execute(f"DELETE FROM {TABLE} WHERE release_reason = 'paid'")
    for name in (
        "ck_generator_source_releases_paid_round_check",
        "ck_generator_source_releases_reason_shape",
        "ck_generator_source_releases_reason_check",
        "ck_generator_source_releases_counts_check",
        "ck_generator_source_releases_bench_floor",
    ):
        op.drop_constraint(op.f(name), TABLE, type_="check")
    op.create_check_constraint(
        op.f(_OLD_COUNTS), TABLE, "seasons >= 1 AND embargo_hours >= 0"
    )
    op.create_check_constraint(op.f(_OLD_BENCH_FLOOR), TABLE, "bench_version >= 16")
    for column, existing_type in (
        ("bench_version", sa.Integer()),
        ("first_season_id", sa.UUID()),
        ("last_season_id", sa.UUID()),
    ):
        op.alter_column(TABLE, column, existing_type=existing_type, nullable=False)
    for column in (
        "notice_release_at",
        "paid_release_at",
        "pinned_release_at",
        "first_paid_round_index",
        "first_paid_at",
        "release_reason",
    ):
        op.drop_column(TABLE, column)
