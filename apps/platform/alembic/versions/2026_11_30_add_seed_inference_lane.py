"""add the dedicated seeding inference lane to grants and requests (SN-508)

Revision ID: 9a4f2c8e7b13
Revises: 7c3e1b9d4a52
Create Date: 2026-11-30

A dedicated seeding inference lane lets agent harnesses run a stronger pinned
model (default ``z-ai/glm-5.3-flash``) during ``POST /seed`` waves under its
own hard dollar cap ($0.50/run), token budget (20M), request budget (4,096),
and concurrency rails (16/ticket), while live QA (``POST /run``) remains locked
to ``openai/gpt-oss-20b`` with its own untouched ``priced-cost-v2`` and
``run-budget-v1`` limits.

Every new grant column defaults to the "lane not granted" value: a NULL
``seed_model`` and zero budgets. Existing grants remain byte-identical, and
seed-lane spend is booked exclusively into ``seed_cost_microusd`` (never into
QA ``ledger_cost_microusd``, ``prompt_tokens``, ``completion_tokens``, or
``cost_microusd``), so exhausting the seed cap declines only ``seed_chat``
calls without exhausting the grant or disrupting live QA.

Both tables are hot. Each table is altered in its own short transaction (never
two hot tables at once, #481): one ``ALTER TABLE`` adds every grant column as a
non-volatile ``NOT NULL DEFAULT`` (metadata only on PostgreSQL 11+) plus a
CHECK ``NOT VALID``; the constraint scans run afterwards under ``SHARE UPDATE
EXCLUSIVE``, which does not block writers. Re-runnable from any point.
"""

from collections.abc import Sequence

from alembic import op
from ditto.db.migration_lock import run_with_retry

revision: str = "9a4f2c8e7b13"
down_revision: str | Sequence[str] | None = "7c3e1b9d4a52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GRANT_CHECK = "ck_inference_grants_inference_grants_seed_accounting"
_KIND_CHECK = "ck_inference_requests_inference_requests_kind"

_GRANT_COLUMNS = (
    ("seed_model", "TEXT"),
    ("seed_prompt_microusd_per_mtok", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_completion_microusd_per_mtok", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_cost_ceiling_microusd", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_request_budget", "INTEGER NOT NULL DEFAULT 0"),
    ("seed_token_budget", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_request_count", "INTEGER NOT NULL DEFAULT 0"),
    ("seed_prompt_tokens", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_completion_tokens", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_cost_microusd", "BIGINT NOT NULL DEFAULT 0"),
    ("seed_active_requests", "INTEGER NOT NULL DEFAULT 0"),
)

_GRANT_CHECK_SQL = (
    "seed_prompt_microusd_per_mtok >= 0 AND seed_completion_microusd_per_mtok >= 0 "
    "AND seed_cost_ceiling_microusd >= 0 AND seed_request_budget >= 0 "
    "AND seed_token_budget >= 0 AND seed_request_count >= 0 "
    "AND seed_prompt_tokens >= 0 AND seed_completion_tokens >= 0 "
    "AND seed_cost_microusd >= 0 AND seed_active_requests >= 0 "
    "AND (seed_model IS NULL OR "
    "(seed_cost_ceiling_microusd > 0 AND seed_request_budget > 0 "
    "AND seed_token_budget > 0))"
)


def upgrade() -> None:
    bind = op.get_bind()
    adds = ", ".join(
        f"ADD COLUMN IF NOT EXISTS {name} {sql}" for name, sql in _GRANT_COLUMNS
    )
    with op.get_context().autocommit_block():
        run_with_retry(
            bind,
            [
                f"ALTER TABLE inference_grants {adds}, "
                f"DROP CONSTRAINT IF EXISTS {_GRANT_CHECK}, "
                f"ADD CONSTRAINT {_GRANT_CHECK} CHECK ({_GRANT_CHECK_SQL}) NOT VALID"
            ],
            "add inference_grants seed lane columns",
        )
        run_with_retry(
            bind,
            [f"ALTER TABLE inference_grants VALIDATE CONSTRAINT {_GRANT_CHECK}"],
            "validate inference_grants seed lane check",
        )
        run_with_retry(
            bind,
            [
                "ALTER TABLE inference_requests "
                f"DROP CONSTRAINT IF EXISTS {_KIND_CHECK}, "
                f"ADD CONSTRAINT {_KIND_CHECK} CHECK ("
                "request_kind IN ('chat', 'embedding', 'decision', 'seed_chat')"
                ") NOT VALID"
            ],
            "widen inference_requests.request_kind for seed_chat",
        )
        run_with_retry(
            bind,
            [f"ALTER TABLE inference_requests VALIDATE CONSTRAINT {_KIND_CHECK}"],
            "validate inference_requests.request_kind",
        )


def downgrade() -> None:
    bind = op.get_bind()
    drops = ", ".join(
        f"DROP COLUMN IF EXISTS {name}" for name, _sql in reversed(_GRANT_COLUMNS)
    )
    with op.get_context().autocommit_block():
        run_with_retry(
            bind,
            ["DELETE FROM inference_requests WHERE request_kind = 'seed_chat'"],
            "drop seed_chat inference requests",
        )
        run_with_retry(
            bind,
            [
                "ALTER TABLE inference_requests "
                f"DROP CONSTRAINT IF EXISTS {_KIND_CHECK}, "
                f"ADD CONSTRAINT {_KIND_CHECK} CHECK "
                "(request_kind IN ('chat', 'embedding', 'decision'))"
            ],
            "narrow inference_requests.request_kind",
        )
        run_with_retry(
            bind,
            [
                "ALTER TABLE inference_grants "
                f"DROP CONSTRAINT IF EXISTS {_GRANT_CHECK}, "
                f"{drops}"
            ],
            "drop inference_grants seed lane columns",
        )
