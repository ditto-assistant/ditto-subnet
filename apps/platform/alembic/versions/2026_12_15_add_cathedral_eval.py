"""Cathedral eval offload: settings, leases, attestations, validator verdicts.

Design: ``docs/design/cathedral-eval-offload.md``. Everything here is new and
touches no existing table. The lane is off until an operator writes a
``mode`` other than ``off``; the seeded singleton row is ``off``.

``cathedral_eval_attestations`` stores every submitted bundle verbatim, the
rejected ones too, so an operator can audit why a replicate was quarantined.
A lease takes at most one result (unique ``lease_id``), and a nonce is
single-use (unique on the lease).

Operator ``reason`` columns are bounded below only, like every other settings
audit trail (``test_operator_reason_fields_have_no_upper_bound``); every other
text column has an explicit upper bound.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c7a4e19d2b60"
down_revision: str | Sequence[str] | None = "9e3d5b7a1c42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)
_HEX64 = "^[0-9a-f]{64}$"
_CODE = "^[a-z][a-z0-9_]{0,63}$"
_PURPOSES = (
    "'legacy_unclassified', 'canonical_quorum', 'continual_retest', "
    "'benchmark_canary', 'generator_round'"
)


def upgrade() -> None:
    op.create_table(
        "cathedral_eval_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("mode", sa.Text(), nullable=False, server_default="off"),
        sa.Column(
            "canary_agent_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column(
            "max_concurrent_rooms", sa.Integer(), nullable=False, server_default="2"
        ),
        sa.Column("dedicated_hotel_id", sa.Text(), nullable=True),
        sa.Column(
            "validator_fallback",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "fallback_after_minutes", sa.Integer(), nullable=False, server_default="60"
        ),
        sa.Column("score_diff_z", sa.Float(), nullable=False, server_default="1.64"),
        sa.Column("runner_policy", postgresql.JSONB(), nullable=True),
        sa.Column(
            "shadow_sample_per_hour", sa.Integer(), nullable=False, server_default="4"
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("updated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="cathedral_eval_settings_singleton_check"),
        sa.CheckConstraint(
            "mode IN ('off', 'shadow', 'canary', 'cutover')",
            name="cathedral_eval_settings_mode_check",
        ),
        sa.CheckConstraint(
            "cardinality(canary_agent_ids) <= 64",
            name="cathedral_eval_settings_canary_count_check",
        ),
        sa.CheckConstraint(
            "max_concurrent_rooms BETWEEN 0 AND 64",
            name="cathedral_eval_settings_rooms_check",
        ),
        sa.CheckConstraint(
            "dedicated_hotel_id IS NULL OR "
            "length(dedicated_hotel_id) BETWEEN 1 AND 128",
            name="cathedral_eval_settings_hotel_check",
        ),
        sa.CheckConstraint(
            "fallback_after_minutes BETWEEN 1 AND 10080",
            name="cathedral_eval_settings_fallback_check",
        ),
        sa.CheckConstraint(
            "score_diff_z > 0 AND score_diff_z <= 10",
            name="cathedral_eval_settings_z_check",
        ),
        sa.CheckConstraint(
            "runner_policy IS NULL OR pg_column_size(runner_policy) <= 65536",
            name="cathedral_eval_settings_policy_size_check",
        ),
        sa.CheckConstraint(
            "shadow_sample_per_hour BETWEEN 0 AND 120",
            name="cathedral_eval_settings_sample_check",
        ),
        sa.CheckConstraint(
            "version >= 0", name="cathedral_eval_settings_version_check"
        ),
        sa.CheckConstraint(
            "updated_by IS NULL OR length(updated_by) BETWEEN 1 AND 320",
            name="cathedral_eval_settings_updated_by_check",
        ),
    )
    op.execute("INSERT INTO cathedral_eval_settings (id) VALUES (1)")

    op.create_table(
        "cathedral_eval_settings_audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        sa.Column("after", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 320",
            name="cathedral_eval_settings_audit_actor_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name="cathedral_eval_settings_audit_reason_check",
        ),
        sa.CheckConstraint(
            "version >= 1", name="cathedral_eval_settings_audit_version_check"
        ),
        sa.UniqueConstraint(
            "version", name="cathedral_eval_settings_audit_version_key"
        ),
    )

    op.create_table(
        "cathedral_eval_leases",
        sa.Column("lease_id", sa.Text(), primary_key=True),
        sa.Column("nonce_hex", sa.Text(), nullable=False),
        sa.Column(
            "agent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("agents.agent_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("miner_hotkey", sa.Text(), nullable=False),
        sa.Column("screened_image_sha256", sa.Text(), nullable=False),
        sa.Column("bench_version", sa.Integer(), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("seed_scope", sa.Text(), nullable=False),
        sa.Column("dataset_sha256", sa.Text(), nullable=True),
        sa.Column("dueling_season_id", sa.Text(), nullable=True),
        sa.Column("dueling_slice_sha256", sa.Text(), nullable=True),
        sa.Column("generator_round_id", sa.Text(), nullable=True),
        sa.Column("replicate", sa.Integer(), nullable=False),
        sa.Column("issued_at", sa.BigInteger(), nullable=False),
        sa.Column("deadline", sa.BigInteger(), nullable=False),
        sa.Column("runner_policy_digest", sa.Text(), nullable=False),
        sa.Column("runner_policy", postgresql.JSONB(), nullable=False),
        sa.Column("weight_eligible", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="issued"),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("worker_id", sa.Text(), nullable=False),
        sa.Column("runner_hotkey", sa.Text(), nullable=False),
        sa.Column("grant_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("exchange_token_digest", sa.Text(), nullable=True),
        sa.Column("failure_code", sa.Text(), nullable=True),
        sa.Column("failure_detail", sa.Text(), nullable=True),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", _TS, nullable=True),
        sa.UniqueConstraint("nonce_hex", name="cathedral_eval_leases_nonce_key"),
        sa.CheckConstraint(
            "lease_id ~ '^cel_[0-9a-f]{32}$'", name="cathedral_eval_leases_id_check"
        ),
        sa.CheckConstraint(
            f"nonce_hex ~ '{_HEX64}'", name="cathedral_eval_leases_nonce_check"
        ),
        sa.CheckConstraint(
            "length(miner_hotkey) BETWEEN 1 AND 64",
            name="cathedral_eval_leases_hotkey_check",
        ),
        sa.CheckConstraint(
            f"screened_image_sha256 ~ '{_HEX64}'",
            name="cathedral_eval_leases_image_check",
        ),
        sa.CheckConstraint(
            "length(seed_scope) BETWEEN 1 AND 64",
            name="cathedral_eval_leases_seed_scope_check",
        ),
        sa.CheckConstraint(
            f"dataset_sha256 IS NULL OR dataset_sha256 ~ '{_HEX64}'",
            name="cathedral_eval_leases_dataset_check",
        ),
        sa.CheckConstraint(
            "dueling_season_id IS NULL OR length(dueling_season_id) BETWEEN 1 AND 64",
            name="cathedral_eval_leases_season_check",
        ),
        sa.CheckConstraint(
            f"dueling_slice_sha256 IS NULL OR dueling_slice_sha256 ~ '{_HEX64}'",
            name="cathedral_eval_leases_slice_check",
        ),
        sa.CheckConstraint(
            "generator_round_id IS NULL OR length(generator_round_id) BETWEEN 1 AND 64",
            name="cathedral_eval_leases_round_check",
        ),
        sa.CheckConstraint(
            "replicate BETWEEN 0 AND 15", name="cathedral_eval_leases_replicate_check"
        ),
        sa.CheckConstraint(
            "deadline > issued_at", name="cathedral_eval_leases_deadline_check"
        ),
        sa.CheckConstraint(
            f"runner_policy_digest ~ '{_HEX64}'",
            name="cathedral_eval_leases_policy_digest_check",
        ),
        sa.CheckConstraint(
            "pg_column_size(runner_policy) <= 65536",
            name="cathedral_eval_leases_policy_size_check",
        ),
        sa.CheckConstraint(
            "status IN ('issued', 'running', 'submitted', 'verified', 'rejected', "
            "'infra_failed', 'expired')",
            name="cathedral_eval_leases_status_check",
        ),
        sa.CheckConstraint(
            "purpose IN ('shadow', 'canary', 'cutover')",
            name="cathedral_eval_leases_purpose_check",
        ),
        sa.CheckConstraint(
            "purpose <> 'shadow' OR NOT weight_eligible",
            name="cathedral_eval_leases_shadow_not_eligible_check",
        ),
        sa.CheckConstraint(
            "length(worker_id) BETWEEN 1 AND 128",
            name="cathedral_eval_leases_worker_check",
        ),
        sa.CheckConstraint(
            "runner_hotkey = 'cathedral-runner:' || lease_id",
            name="cathedral_eval_leases_runner_check",
        ),
        sa.CheckConstraint(
            f"exchange_token_digest IS NULL OR exchange_token_digest ~ '{_HEX64}'",
            name="cathedral_eval_leases_token_digest_check",
        ),
        sa.CheckConstraint(
            f"failure_code IS NULL OR failure_code ~ '{_CODE}'",
            name="cathedral_eval_leases_failure_code_check",
        ),
        sa.CheckConstraint(
            "failure_detail IS NULL OR length(failure_detail) <= 2000",
            name="cathedral_eval_leases_failure_detail_check",
        ),
    )
    op.create_index(
        "cathedral_eval_leases_status_idx", "cathedral_eval_leases", ["status"]
    )
    op.create_index(
        "cathedral_eval_leases_agent_idx",
        "cathedral_eval_leases",
        ["agent_id", "created_at"],
    )
    op.create_index(
        "cathedral_eval_leases_created_idx", "cathedral_eval_leases", ["created_at"]
    )

    op.create_table(
        "cathedral_eval_attestations",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Text(),
            sa.ForeignKey("cathedral_eval_leases.lease_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("bench_version", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("bundle_sha256", sa.Text(), nullable=False),
        sa.Column("bundle", postgresql.JSONB(), nullable=False),
        sa.Column("platform_verdict", sa.Text(), nullable=False),
        sa.Column("rejection_code", sa.Text(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("verifier_package_version", sa.Text(), nullable=False),
        sa.Column("composite_micros", sa.BigInteger(), nullable=True),
        sa.Column("composite_stderr_micros", sa.BigInteger(), nullable=True),
        sa.Column("cost_nano_usd", sa.BigInteger(), nullable=True),
        sa.Column("wall_ms", sa.BigInteger(), nullable=True),
        sa.Column("hotel", sa.Text(), nullable=True),
        sa.Column("measurement", sa.Text(), nullable=True),
        sa.Column("tenancy", sa.Text(), nullable=True),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("lease_id", name="cathedral_eval_attestations_lease_key"),
        sa.UniqueConstraint(
            "bundle_sha256", name="cathedral_eval_attestations_bundle_key"
        ),
        sa.CheckConstraint(
            f"bundle_sha256 ~ '{_HEX64}'",
            name="cathedral_eval_attestations_bundle_sha_check",
        ),
        sa.CheckConstraint(
            "pg_column_size(bundle) <= 16777216",
            name="cathedral_eval_attestations_bundle_size_check",
        ),
        sa.CheckConstraint(
            "purpose IN ('shadow', 'canary', 'cutover')",
            name="cathedral_eval_attestations_purpose_check",
        ),
        sa.CheckConstraint(
            "platform_verdict IN ('verified', 'rejected')",
            name="cathedral_eval_attestations_verdict_check",
        ),
        sa.CheckConstraint(
            "(platform_verdict = 'rejected') = (rejection_code IS NOT NULL)",
            name="cathedral_eval_attestations_code_check",
        ),
        sa.CheckConstraint(
            f"rejection_code IS NULL OR rejection_code ~ '{_CODE}'",
            name="cathedral_eval_attestations_code_shape_check",
        ),
        sa.CheckConstraint(
            "detail IS NULL OR length(detail) <= 2000",
            name="cathedral_eval_attestations_detail_check",
        ),
        sa.CheckConstraint(
            "length(verifier_package_version) BETWEEN 1 AND 32",
            name="cathedral_eval_attestations_verifier_check",
        ),
        sa.CheckConstraint(
            "hotel IS NULL OR length(hotel) BETWEEN 1 AND 128",
            name="cathedral_eval_attestations_hotel_check",
        ),
        sa.CheckConstraint(
            "measurement IS NULL OR measurement ~ '^[0-9a-f]{96}$'",
            name="cathedral_eval_attestations_measurement_check",
        ),
        sa.CheckConstraint(
            "tenancy IS NULL OR length(tenancy) BETWEEN 1 AND 32",
            name="cathedral_eval_attestations_tenancy_check",
        ),
    )
    op.create_index(
        "cathedral_eval_attestations_agent_idx",
        "cathedral_eval_attestations",
        ["agent_id", "id"],
    )
    op.create_index(
        "cathedral_eval_attestations_verdict_idx",
        "cathedral_eval_attestations",
        ["platform_verdict", "id"],
    )

    op.create_table(
        "cathedral_eval_validator_verdicts",
        sa.Column(
            "bundle_sha256",
            sa.Text(),
            sa.ForeignKey(
                "cathedral_eval_attestations.bundle_sha256", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("validator_hotkey", sa.Text(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("protocol", sa.Integer(), nullable=True),
        sa.Column("reported_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint(
            "bundle_sha256",
            "validator_hotkey",
            name="cathedral_eval_validator_verdicts_pkey",
        ),
        sa.CheckConstraint(
            "length(validator_hotkey) BETWEEN 1 AND 64",
            name="cathedral_eval_validator_verdicts_hotkey_check",
        ),
        sa.CheckConstraint(
            "verdict IN ('verified', 'rejected')",
            name="cathedral_eval_validator_verdicts_verdict_check",
        ),
        sa.CheckConstraint(
            f"code IS NULL OR code ~ '{_CODE}'",
            name="cathedral_eval_validator_verdicts_code_check",
        ),
    )
    op.create_index(
        "cathedral_eval_validator_verdicts_hotkey_idx",
        "cathedral_eval_validator_verdicts",
        ["validator_hotkey", "reported_at"],
    )

    # The room's inference grant needs the live ticket every relay admission
    # locks. Metadata-only replacement, exactly as the canary and generator
    # round migrations swapped the same constraint; no ticket row changes.
    op.drop_constraint(
        "validator_tickets_purpose_valid", "validator_tickets", type_="check"
    )
    op.create_check_constraint(
        "validator_tickets_purpose_valid",
        "validator_tickets",
        f"purpose IN ({_PURPOSES}, 'cathedral_eval')",
    )


def downgrade() -> None:
    # Refuse downgrade while any Cathedral room has an active lease or live
    # runner ticket, rather than deleting rows backing an active inference grant.
    conn = op.get_bind()
    active_tickets = conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM validator_tickets "
            "WHERE purpose = 'cathedral_eval' AND status = 'issued'"
        )
    ).scalar_one()
    active_leases = conn.execute(
        sa.text(
            "SELECT COUNT(*) FROM cathedral_eval_leases "
            "WHERE status IN ('issued', 'running')"
        )
    ).scalar_one()
    if active_tickets or active_leases:
        raise RuntimeError(
            "Refusing Cathedral eval downgrade while "
            f"{active_leases} active lease(s) and {active_tickets} issued "
            "cathedral_eval ticket(s) remain; drain and close them first."
        )
    op.execute("DELETE FROM validator_tickets WHERE purpose = 'cathedral_eval'")
    op.drop_constraint(
        "validator_tickets_purpose_valid", "validator_tickets", type_="check"
    )
    op.create_check_constraint(
        "validator_tickets_purpose_valid",
        "validator_tickets",
        f"purpose IN ({_PURPOSES})",
    )
    op.drop_table("cathedral_eval_validator_verdicts")
    op.drop_table("cathedral_eval_attestations")
    op.drop_table("cathedral_eval_leases")
    op.drop_table("cathedral_eval_settings_audit")
    op.drop_table("cathedral_eval_settings")
