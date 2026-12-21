"""Add hardened mac-runner v1.26.1 binary SHA-256 to Mac Compute allowlist.

Updates ``mac_compute_im_settings.allowed_binary_sha256s`` default and existing
singleton row to include the signed and Apple-notarized ``mac-runner v1.26.1``
(multi-pass adversarial security hardening release) SHA-256 alongside ``v1.26.0``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b38f0c6d5e29"
down_revision: str | Sequence[str] | None = "a27e9b5c4d18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_V126_BINARY_SHA256 = "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201"
_V1261_BINARY_SHA256 = (
    "65638d4cf2e83ce0b9ee678606142fd2a34fe2f455fa5ea4f5580f782cae3198"
)


def upgrade() -> None:
    op.alter_column(
        "mac_compute_im_settings",
        "allowed_binary_sha256s",
        existing_type=postgresql.JSONB(),
        existing_nullable=False,
        server_default=sa.text(
            f'\'["{_V1261_BINARY_SHA256}", "{_V126_BINARY_SHA256}"]\'::jsonb'
        ),
    )
    op.execute(
        sa.text(
            f"""
            UPDATE mac_compute_im_settings
            SET allowed_binary_sha256s =
                    '["{_V1261_BINARY_SHA256}"]'::jsonb || allowed_binary_sha256s,
                version = version + 1,
                updated_at = NOW()
            WHERE id = 1
              AND NOT (allowed_binary_sha256s @> '["{_V1261_BINARY_SHA256}"]'::jsonb)
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            f"""
            UPDATE mac_compute_im_settings
            SET allowed_binary_sha256s =
                    allowed_binary_sha256s - '{_V1261_BINARY_SHA256}',
                version = version + 1,
                updated_at = NOW()
            WHERE id = 1
              AND (allowed_binary_sha256s @> '["{_V1261_BINARY_SHA256}"]'::jsonb)
            """
        )
    )
    op.alter_column(
        "mac_compute_im_settings",
        "allowed_binary_sha256s",
        existing_type=postgresql.JSONB(),
        existing_nullable=False,
        server_default=sa.text(f"'[\"{_V126_BINARY_SHA256}\"]'::jsonb"),
    )
