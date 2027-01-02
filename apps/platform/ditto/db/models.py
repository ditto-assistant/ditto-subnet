"""SQLAlchemy 2.0 declarative models for the Ditto data layer.

Alembic migrations under :file:`alembic/versions/` own the schema;
these models describe it in Python so :class:`AsyncSession` queries
hydrate into typed objects. Models and migrations must stay in sync.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy import (
    UUID as SaUUID,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TIMESTAMP

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus

# Per-case detail is a JSON blob: JSONB on Postgres (indexable, compact),
# plain JSON on the SQLite unit-test fallback. The variant keeps one model
# working across both dialects.
_JSON_VARIANT = JSON().with_variant(JSONB(), "postgresql")
_NULLABLE_JSON_VARIANT = JSON(none_as_null=True).with_variant(
    JSONB(none_as_null=True), "postgresql"
)

# Naming convention so alembic autogenerate produces deterministic constraint
# names instead of random SHA suffixes.
_NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base for every Ditto ORM model."""

    metadata = MetaData(naming_convention=_NAMING_CONVENTION)


class PrivateBenchmarkDataset(Base):
    """Immutable private bytes, never a public dataset projection.

    The migration also rejects UPDATE/DELETE so a pinned identity cannot be
    silently regenerated. No activation or qualification is implied by a row.
    """

    __tablename__ = "private_benchmark_datasets"
    __table_args__ = (
        UniqueConstraint("identity_sha256"),
        CheckConstraint("bench_version = 13 AND seed >= 0", name="version_seed"),
        CheckConstraint("run_size IN ('small', 'medium', 'full')", name="run_size"),
        CheckConstraint("length(scope) BETWEEN 1 AND 256", name="scope"),
        CheckConstraint(
            "octet_length(base_bytes) BETWEEN 1 AND 33554432 AND "
            "octet_length(dataset_bytes) BETWEEN 1 AND 33554432",
            name="size",
        ),
        CheckConstraint(
            "base_sha256 = encode(sha256(base_bytes), 'hex') AND "
            "dataset_sha256 = encode(sha256(dataset_bytes), 'hex') AND "
            "validation_receipt_sha256 = "
            "encode(sha256(validation_receipt_bytes), 'hex') AND "
            "octet_length(validation_receipt_bytes) BETWEEN 1 AND 33554432",
            name="content_hashes",
        ),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' AND "
            "transform_profile_sha256 ~ '^[0-9a-f]{64}$' AND "
            "validation_receipt_sha256 ~ '^[0-9a-f]{64}$'",
            name="digest_format",
        ),
    )

    dataset_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_size: Mapped[str] = mapped_column(Text, nullable=False)
    transform_profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    validation_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    validation_receipt_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    base_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    base_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    dataset_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class PrivateBenchmarkPreparation(Base):
    """Durable, fenced preparation intent; no lease or qualification authority."""

    __tablename__ = "private_benchmark_preparations"
    __table_args__ = (
        UniqueConstraint("identity_sha256"),
        ForeignKeyConstraint(["dataset_id"], ["private_benchmark_datasets.dataset_id"]),
        CheckConstraint("bench_version = 13 AND seed >= 0", name="version_seed"),
        CheckConstraint("run_size IN ('small', 'medium', 'full')", name="run_size"),
        CheckConstraint("length(scope) BETWEEN 1 AND 256", name="scope"),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' AND "
            "transform_profile_sha256 ~ '^[0-9a-f]{64}$'",
            name="digest_format",
        ),
        CheckConstraint(
            "octet_length(surface_salt) = 8 AND "
            "surface_salt <> decode('0000000000000000', 'hex')",
            name="salt",
        ),
        CheckConstraint(
            "state IN ('pending', 'running', 'ready', 'failed') AND "
            "attempts BETWEEN 0 AND 3",
            name="state_attempts",
        ),
        CheckConstraint(
            "(state = 'running') = (claim_until IS NOT NULL) AND "
            "(state <> 'running' OR claim_token IS NOT NULL) AND "
            "(state = 'ready') = (dataset_id IS NOT NULL)",
            name="state_binding",
        ),
        Index(
            "ix_private_benchmark_preparation_claim",
            "transform_profile_sha256",
            "state",
            "created_at",
        ),
    )

    preparation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    run_size: Mapped[str] = mapped_column(Text, nullable=False)
    transform_profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    surface_salt: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    claim_token: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    claim_until: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    dataset_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    failure_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


BUILTIN_ORACLE_HOTKEY = "ditto:builtin:generator-frontier-oracle"
"""``agents.miner_hotkey`` of the built-in frontier oracle
(:mod:`ditto.db.builtin_oracle`). Not an SS58 address."""


class Agent(Base):
    """One row of the ``agents`` table.

    Represents a single miner submission. Lifecycle is tracked through
    :class:`AgentStatus`; transitions are owned by the upload, evaluator,
    and scoring modules.
    """

    __tablename__ = "agents"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    """Primary key. Client-generated UUID supplied at INSERT time."""

    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 hotkey of the submitting miner."""

    name: Mapped[str] = mapped_column(Text, nullable=False)
    """Human-friendly agent name supplied by the miner."""

    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Immutable revision within ``(miner_hotkey, name)``; null for legacy rows."""

    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    """SHA-256 of the uploaded tarball, hex encoded."""

    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Uploaded tarball size in bytes. Nullable for rows written before the
    ledger migration; a cheap near-dup signal (a copy has a near-identical size)."""

    # The four anti-copy sketch columns below hold multi-hundred-KB JSON blobs
    # (k=256 minhash arrays, embedding vectors). They are deferred behind the
    # "anticopy" group: the dominant DB cost in production was serializing them
    # on every Agent read (leaderboard/ticket/screener paths that never look at
    # them). Readers that DO need them — the scoring gate, the admin copy-review
    # comparison, the fingerprint backfill — load with
    # ``undefer_group("anticopy")`` / ``include_anticopy=True``; under the async
    # session a forgotten undefer fails loudly (MissingGreenlet) rather than
    # silently re-fetching.
    content_fingerprint: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True, deferred=True, deferred_group="anticopy"
    )

    """Shingle MinHash sketch of the tarball source (see
    :mod:`ditto.api_server.fingerprint`). Feeds the anti-copy gate's content-level
    signal: a reindented/renamed/reformatted or locally-edited copy keeps a
    near-identical fingerprint even when its byte size drifts past the
    ``size_bytes`` tolerance. Nullable for rows written before this landed and for
    tarballs that were unreadable/empty at upload (the gate reads null as "no
    content match")."""

    structural_fingerprint: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True, deferred=True, deferred_group="anticopy"
    )
    """AST-level shingle MinHash sketch of the crate, same ``{v,k,card,m}`` shape as
    :attr:`content_fingerprint` (see the dittobench ``astfp`` package). Computed by
    dittobench where the crate is unpacked and a Rust parser exists, it hashes only
    the parse-tree *shape*, so it survives identifier renaming that the lexical
    channel misses. Arrives (unsigned, advisory) on the score report and is written
    at score time. Nullable: null before this landed, on the local harness_url
    path, or when the crate has no parseable Rust."""

    normalized_source_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    """SHA-256 (hex) of the crate's canonicalized source — comments stripped,
    whitespace removed, files sorted (see
    :func:`ditto.api_server.fingerprint.compute_normalized_source_hash`). Feeds the
    anti-copy gate's "exact-repack" signal: an *equality* match means the same
    source repackaged (reformat / re-comment / file rename+reorder), which the
    ``sha256`` and shingle sketches miss. Computed at upload. Nullable for rows
    written before this landed and for tarballs unreadable/empty at upload (the
    gate reads null as "no repack match")."""

    dataset_seed: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """The per-submission dataset seed the platform generated at job-ready
    (``uploaded -> evaluating``). All k=3 validators score against THIS seed, so
    their scores are comparable (the median-of-3 is over one dataset). Fresh and
    unpredictable per submission, so a published run's answer key does not help the
    miner's next (differently-seeded) submission. Null until the agent is promoted
    to ``evaluating``. Bounded to the signed 64-bit range ``scores.seed`` stores."""

    dataset_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    """SHA-256 (hex) of the fully-rendered dataset the generate service produced
    for ``dataset_seed`` (the DatasetArtifact digest). Issued to every validator in
    the ticket; the validator's scoring call regenerates the dataset from the seed
    and the scoring API fails if it does not hash to this — tamper-evidence that
    all three validators scored the exact dataset the platform pinned. Null until
    job-ready."""

    dataset_run_size: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The generator profile the dataset was built with (``small|medium|full``),
    issued with the ticket so the validator's scoring call uses the same profile.
    Null until job-ready."""

    dataset_seed_block: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Number of the on-chain block whose hash the ``dataset_seed`` was derived
    from (see :mod:`ditto.api_server.onchain_seed`). Pinned at job-ready so anyone
    can fetch that block, recompute ``derive_seed(block_hash, agent_id)``, and
    verify the seed the platform published — the seed is not platform-chosen. Null
    until job-ready, or when chain-derivation is unavailable (fallback path)."""

    dataset_seed_block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Hex hash of :attr:`dataset_seed_block`, stored alongside the number so a
    verifier need not trust the platform's block lookup: it recomputes the seed
    directly from this hash + the agent id. Null until job-ready / on fallback."""

    code_embedding: Mapped[list | None] = mapped_column(
        _JSON_VARIANT, nullable=True, deferred=True, deferred_group="anticopy"
    )
    """Unit-norm code-embedding vector (JSON float array) of the crate's canonical
    source, from the self-hosted the code-embedding signal embedding service (see
    :mod:`ditto.api_server.embedding`). The rename/refactor-robust anti-copy signal:
    a code embedder scores a renamed+refactored copy high but a genuinely different
    agent low, so it is orthogonal to same-harness convergence. Stored in shadow
    mode — computed for every agent (calibration + retroactive) but not yet a hold
    trigger. Nullable before this landed, when the embedder is disabled
    (``CODE_EMBEDDER_URL`` unset), or on any best-effort embed failure."""

    code_embed_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    """``model@revision`` provenance tag of :attr:`code_embedding` (see
    :attr:`ditto.api_server.embedding.EmbeddingConfig.model_tag`). Lets a model
    change drive a re-embed sweep, and lets the gate compare only same-model vectors
    (a cross-model cosine is meaningless). Nullable alongside the vector."""

    prompt_fingerprint: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True, deferred=True, deferred_group="anticopy"
    )
    """Word-shingle MinHash sketch of the crate's prompt-length string literals
    (see :func:`ditto.api_server.fingerprint.compute_prompt_fingerprint`), same
    ``{v,k,card,m}`` shape as :attr:`content_fingerprint` but with a string ``v`` so
    it never compares against the lexical/structural channels. The prompt
    surface: because it hashes string *contents*, it survives identifier renaming
    that defeats the lexical + normalized-source channels. Computed at upload.
    Stored in shadow mode — captured for every agent (calibration + retroactive
    analysis) but not yet a hold trigger on its own, since honest agents on the same
    reference harness share scaffolding prompts and the orthogonal-to-convergence
    signals it must fuse with are not built yet. Nullable before this landed / no
    prompt-length literal / unreadable tarball."""

    duplicate_of: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Set when the anti-copy gate holds this agent in ``ath_pending_review``:
    the ``agent_id`` of the earlier submission it appears to duplicate."""

    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Human-readable reason a held agent was routed to review (audit trail)."""

    screening_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Public-safe reason category for a failed build/serve screen.

    The screener's raw ``detail`` may contain an untrusted Docker build-log tail,
    so the endpoint maps it to a fixed category before persisting it here.
    """

    screening_reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Stable public/operator-safe machine code for the screening outcome."""

    screening_policy_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    """Latest anti-cheat screening policy this submission passed.

    Zero marks submissions screened before policy attestation was introduced.
    Validators may score only submissions at the platform's required version.
    """

    screened_image_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    """SHA-256 of the screener-exported Docker image archive."""

    screened_image_size_bytes: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    """Exact byte size of the screener-exported Docker image archive."""

    screened_image_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Docker content ID verified by the screener and each validator."""

    screened_image_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Screener-owned tag expected inside the Docker save archive."""

    screened_image_upload_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Platform-minted immutable multipart object identity."""

    screened_image_verified_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When the platform streamed and verified the complete archive bytes."""

    shadow: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    """Whether this submission runs in *shadow mode*.

    A shadow submission is scored and screened exactly like any other -- the
    miner gets a real composite and per-category feedback -- but it is never
    ranked on the public leaderboard, never folded into validator weights, and
    never counts toward a bench-version authority quorum. Shadow is the
    per-submission dial that lets an unproven or opt-in router be graded without
    displacing proven work; the ranking machinery reads it as ``eligible =
    False`` (see :func:`ditto.db.queries.scores._is_ranked` consumers). This is
    distinct from the contract-dimension ``weight_eligible`` flag (a property of
    an entire competition dimension) and from the per-run ``eligible`` computed
    from case count and composite: shadow is an owner-set property of one
    submission that *forces* ``eligible`` low regardless of how well it scores."""

    status: Mapped[AgentStatus] = mapped_column(
        Enum(
            AgentStatus,
            name="agentstatus",
            values_callable=lambda enum_cls: [m.value for m in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
        server_default=text("'uploaded'"),
    )
    """Current state in the submission state machine."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """Upload timestamp (UTC)."""

    __table_args__ = (
        UniqueConstraint(
            "agent_id", "miner_hotkey", name="agents_agent_id_miner_hotkey_key"
        ),
        # Unconditional, exactly as 2026_07_15_add_agent_versions.py creates
        # it. This used to carry `.ddl_if(dialect="postgresql")`, which was
        # only ever an accommodation for the SQLite test tier: the gate made
        # `create_all` skip it, so tests could seed several simultaneous
        # agents sharing one `(hotkey, name, version)` identity -- rows
        # production has always forbidden. #446 deleted that tier; nothing
        # builds this schema on SQLite any more, so the gate is dead.
        UniqueConstraint(
            "miner_hotkey",
            "name",
            "version",
            name="agents_hotkey_name_version_key",
        ),
        CheckConstraint(
            "version IS NULL OR version > 0", name="agents_version_positive_check"
        ),
        CheckConstraint(
            "(screened_image_sha256 IS NULL AND screened_image_size_bytes IS NULL "
            "AND screened_image_id IS NULL AND screened_image_ref IS NULL "
            "AND screened_image_upload_id IS NULL "
            "AND screened_image_verified_at IS NULL) OR "
            "(length(screened_image_sha256) = 64 AND screened_image_size_bytes > 0 "
            "AND length(screened_image_id) = 71 AND length(screened_image_ref) > 0 "
            "AND screened_image_upload_id IS NOT NULL "
            "AND screened_image_verified_at IS NOT NULL)",
            name="agents_screened_image_fields_check",
        ),
        CheckConstraint(
            f"miner_hotkey <> '{BUILTIN_ORACLE_HOTKEY}' "
            "OR (status = 'rejected' AND name = 'generator-frontier-oracle' "
            "AND screened_image_id IS NULL)",
            name="agents_builtin_oracle_check",
        ),
        Index("agents_miner_hotkey_idx", "miner_hotkey"),
        Index("agents_sha256_idx", "sha256"),
        # Operator submission search: exact name and literal ``LIKE 'x%'``
        # prefix. ``text_pattern_ops`` because the collation is not ``C``.
        Index(
            "agents_name_pattern_idx",
            "name",
            postgresql_ops={"name": "text_pattern_ops"},
        ),
        Index("agents_created_agent_idx", "created_at", "agent_id"),
        # Exact-repack duplicate lookups for the quarantine review console.
        Index("agents_normalized_source_hash_idx", "normalized_source_hash"),
        Index(
            "agents_status_evaluating_idx",
            "status",
            postgresql_where=text("status = 'evaluating'"),
        ),
        # Screener polls for agents in the 'uploaded' state; a partial index
        # keeps that lookup cheap (mirrors the evaluating index).
        Index(
            "agents_status_uploaded_idx",
            "status",
            postgresql_where=text("status = 'uploaded'"),
        ),
        # The validator's ledger read (GET /scoring/scores) selects agents in
        # 'scored'; a partial index keeps that scan cheap (mirrors the two above).
        Index(
            "agents_status_scored_idx",
            "status",
            postgresql_where=text("status = 'scored'"),
        ),
        # ``duplicate_of`` points at the earlier submission a held agent copies.
        ForeignKeyConstraint(
            ["duplicate_of"],
            ["agents.agent_id"],
            ondelete="SET NULL",
            name="agents_duplicate_of_fkey",
        ),
    )


class ScreenedImageUpload(Base):
    """Attempt-bound multipart upload verified before a passing verdict."""

    __tablename__ = "screened_image_uploads"

    image_upload_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    storage_upload_id: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    image_id: Mapped[str] = mapped_column(Text, nullable=False)
    image_ref: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="initiated"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="screened_image_uploads_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="screened_image_uploads_attempt_id_fkey",
        ),
        CheckConstraint(
            "status IN ('initiated', 'verified', 'aborted')",
            name="screened_image_uploads_status_check",
        ),
        CheckConstraint("size_bytes > 0", name="screened_image_uploads_size_check"),
        Index("screened_image_uploads_attempt_idx", "attempt_id"),
        Index("screened_image_uploads_status_expires_idx", "status", "expires_at"),
    )


class ScreeningAttempt(Base):
    """One claimed, versioned screening lease for a submission."""

    __tablename__ = "screening_attempts"

    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    # Pinned when a new lease is created. Legacy attempts remain NULL and
    # cannot establish the unchanged-artifact prerequisite for v13 finality.
    artifact_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    public_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_lane: Mapped[str | None] = mapped_column(Text, nullable=True)
    private_failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    private_failure_log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_captured_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    duplicate_of: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    build_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    review_settings_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    review_settings_instance_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_settings_scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_settings_checksum: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Lineage-scoped review: the same-owner prior version whose diff and
    # review history scope this attempt's model review (chosen at claim), and
    # the scope/digest of the exact packet the worker fetched. NULL scope and
    # digest mean the packet was never fetched; a NULL parent is a full review.
    lineage_parent_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    lineage_scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage_packet_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Why a bound packet went full (reason strings; empty for diff) and which
    # kind of reference it was diffed against. NULL before this was recorded.
    lineage_full_review_reasons: Mapped[list | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    lineage_reference_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Size of the bound packet's diff against its reference (every changed
    # file and added+removed line, not only what the packet kept). NULL when
    # no packet was bound or it predates this record.
    lineage_changed_file_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    lineage_changed_line_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    """This attempt only rebuilds an already-adjudicated submission's missing
    prerequisites (screened image / dataset); the screener must NOT re-run the
    anti-cheat source review and cannot quarantine. Set when an EVALUATING agent
    on the current policy is re-claimed — its review was already cleared, so a
    re-screen would wrongly re-judge an approved artifact."""

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="screening_attempts_agent_id_fkey",
        ),
        CheckConstraint(
            "artifact_sha256 IS NULL OR length(artifact_sha256) = 64",
            name="screening_attempts_artifact_sha_check",
        ),
        ForeignKeyConstraint(
            ["duplicate_of"],
            ["agents.agent_id"],
            ondelete="SET NULL",
            name="screening_attempts_duplicate_of_fkey",
        ),
        ForeignKeyConstraint(
            ["lineage_parent_agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="screening_attempts_lineage_parent_fkey",
        ),
        # The claim names the parent before any packet exists; scope and
        # digest bind together on the first packet fetch. A parent with no
        # scope or digest is therefore a claimed attempt whose packet was
        # never fetched (an ordinary full review), not a partial binding.
        CheckConstraint(
            "(lineage_scope IS NULL AND lineage_packet_sha256 IS NULL) OR "
            "(lineage_parent_agent_id IS NOT NULL "
            "AND lineage_scope IN ('diff', 'full') "
            "AND length(lineage_packet_sha256) = 64)",
            name="screening_attempts_lineage_binding_check",
        ),
        CheckConstraint(
            "lineage_scope IS NOT NULL OR (lineage_full_review_reasons IS NULL "
            "AND lineage_reference_kind IS NULL)",
            name="screening_attempts_lineage_record_check",
        ),
        CheckConstraint(
            "lineage_reference_kind IS NULL OR lineage_reference_kind IN "
            "('same_owner_version', 'same_owner', 'released_base')",
            name="screening_attempts_lineage_reference_kind_check",
        ),
        CheckConstraint(
            "policy_version > 0",
            name="screening_attempts_policy_version_check",
        ),
        CheckConstraint(
            "status IN ('running', 'passed', 'rejected', 'failed', 'expired', "
            "'quarantined')",
            name="screening_attempts_status_check",
        ),
        CheckConstraint(
            "deadline >= started_at",
            name="screening_attempts_deadline_check",
        ),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name="screening_attempts_finished_check",
        ),
        CheckConstraint(
            # Verbatim from 2026_07_15_add_exact_duplicate_precheck.py, which
            # creates this constraint *name* with this predicate. `models.py`
            # used to declare the same name as `length(reason_code) BETWEEN 1
            # AND 64` -- strictly weaker, so tests accepted reason codes
            # production rejects (`suspicious_source` with an underscore was
            # one, and #446 had to hyphenate three fixtures).
            "reason_code IS NULL OR reason_code ~ '^[a-z0-9][a-z0-9-]{0,63}$'",
            name="screening_attempts_reason_code_check",
        ),
        CheckConstraint(
            "(review_settings_revision IS NULL "
            "AND review_settings_instance_id IS NULL "
            "AND review_settings_scope IS NULL "
            "AND review_settings_checksum IS NULL) OR "
            "(review_settings_revision > 0 "
            "AND review_settings_instance_id IS NOT NULL "
            "AND review_settings_scope IS NOT NULL "
            "AND length(review_settings_checksum) = 64)",
            name="screening_attempts_review_settings_binding_check",
        ),
        Index("screening_attempts_agent_started_idx", "agent_id", "started_at"),
        # Bounds the fleet breaker's scan under the global claim lock. Must stay
        # in step with ``screening_infra_retry._infra_failure_filters``.
        Index(
            "screening_attempts_infra_failed_idx",
            "finished_at",
            postgresql_where=text(
                "status = 'failed' AND reason_code IN "
                "('docker-build-infrastructure', 'worker-claim-not-started', "
                "'l2-runtime-evidence-unavailable', "
                "'source-review-adjudicator-key-unavailable', "
                "'image-upload-platform-unavailable', 'l2-late-result', "
                "'executor-isolation-unavailable')"
            ),
            sqlite_where=text(
                "status = 'failed' AND reason_code IN "
                "('docker-build-infrastructure', 'worker-claim-not-started', "
                "'l2-runtime-evidence-unavailable', "
                "'source-review-adjudicator-key-unavailable', "
                "'image-upload-platform-unavailable', 'l2-late-result', "
                "'executor-isolation-unavailable')"
            ),
        ),
        Index(
            "screening_attempts_one_running_idx",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
    )


class ScreeningVerificationReceipt(Base):
    """Artifact-bound evidence receipt, never itself a CLEAR or a completed check.

    Only a future trusted verification runner may append these rows. A receipt
    proves that Platform retained a digest for one check; it does not attest
    that the check passed, that a private package met its minimum profile, or
    that the full policy-v13 verification set is complete.
    """

    __tablename__ = "screening_verification_receipts"

    receipt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    check_code: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    challenge_manifest_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        CheckConstraint("length(artifact_sha256) = 64", name="svr_artifact_sha_check"),
        CheckConstraint("length(evidence_sha256) = 64", name="svr_evidence_sha_check"),
        CheckConstraint(
            "image_sha256 IS NULL OR length(image_sha256) = 64",
            name="svr_image_sha_check",
        ),
        CheckConstraint(
            "profile_sha256 IS NULL OR length(profile_sha256) = 64",
            name="svr_profile_sha_check",
        ),
        CheckConstraint(
            "challenge_manifest_sha256 IS NULL "
            "OR length(challenge_manifest_sha256) = 64",
            name="svr_manifest_sha_check",
        ),
        CheckConstraint("policy_version > 0", name="svr_policy_version_check"),
        CheckConstraint(
            "length(check_code) BETWEEN 1 AND 64", name="svr_check_code_check"
        ),
        CheckConstraint(
            "length(worker_hotkey) BETWEEN 1 AND 120", name="svr_worker_check"
        ),
        Index("svr_attempt_created_idx", "attempt_id", "created_at", "receipt_id"),
    )


class V13KnownBenignControlApproval(Base):
    """Append-only operator approval of one exact, verified clean image.

    This records provenance only. Platform cannot prove semantic benignness from
    the supplied review digest, and this row never authorizes a V13 verdict.
    """

    __tablename__ = "v13_known_benign_control_approvals"

    approval_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    review_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    approval_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["attempt_id"], ["screening_attempts.attempt_id"], ondelete="RESTRICT"
        ),
        UniqueConstraint("attempt_id", "profile_sha256"),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"v13kb_{name}_check")
            for name in (
                "artifact_sha256",
                "image_sha256",
                "profile_sha256",
                "review_evidence_sha256",
                "approval_receipt_sha256",
            )
        ),
        CheckConstraint("length(actor) BETWEEN 1 AND 120", name="v13kb_actor"),
        CheckConstraint("length(reason) >= 8", name="v13kb_reason"),
    )


class V13OfficialControlImage(Base):
    """An operator-produced official image; never an economic miner record."""

    __tablename__ = "v13_official_control_images"

    control_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    fixture_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_id: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    producer: Mapped[str] = mapped_column(Text, nullable=False)
    staging_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    verified_storage_key: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["fixture_id"],
            ["screener_l2_report_canaries.canary_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("request_id"),
        CheckConstraint("artifact_sha256 ~ '^[0-9a-f]{64}$'", name="v13oci_artifact"),
        CheckConstraint("image_sha256 ~ '^[0-9a-f]{64}$'", name="v13oci_image"),
        CheckConstraint("image_id ~ '^sha256:[0-9a-f]{64}$'", name="v13oci_image_id"),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 8589934592", name="v13oci_size"
        ),
        CheckConstraint("length(producer) BETWEEN 1 AND 320", name="v13oci_producer"),
        CheckConstraint(
            "(verified_at IS NULL) = (verified_storage_key IS NULL)",
            name="v13oci_verified_pair",
        ),
    )


class V13OfficialControlApproval(Base):
    """Append-only independent operator attestation for one official image."""

    __tablename__ = "v13_official_control_approvals"

    approval_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    control_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    review_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    approval_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["control_id"],
            ["v13_official_control_images.control_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("control_id", "profile_sha256"),
        *(
            CheckConstraint(f"{name} ~ '^[0-9a-f]{{64}}$'", name=f"v13oca_{name}")
            for name in (
                "profile_sha256",
                "review_evidence_sha256",
                "approval_receipt_sha256",
            )
        ),
        CheckConstraint("length(actor) BETWEEN 1 AND 320", name="v13oca_actor"),
        CheckConstraint("length(reason) >= 8", name="v13oca_reason"),
    )


class V13PrivateGenerationGroup(Base):
    """One pre-randomness DB-time event shared by target and clean roles."""

    __tablename__ = "v13_private_generation_groups"

    group_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    target_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    target_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    target_artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    target_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    control_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    control_artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    approval_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    approval_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    target_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["target_agent_id"], ["agents.agent_id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["target_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["control_agent_id"], ["agents.agent_id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["control_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["approval_id"],
            ["v13_known_benign_control_approvals.approval_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("target_attempt_id"),
        CheckConstraint("target_agent_id <> control_agent_id", name="v13pg_distinct"),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"v13pg_{name}_check")
            for name in (
                "target_artifact_sha256",
                "target_image_sha256",
                "control_artifact_sha256",
                "control_image_sha256",
                "approval_receipt_sha256",
                "profile_sha256",
                "target_receipt_sha256",
                "control_receipt_sha256",
            )
        ),
        CheckConstraint("length(actor) BETWEEN 1 AND 120", name="v13pg_actor"),
    )


class ScreeningPrivatePackageRegistration(Base):
    """Operator-registered V13 manifest identity; never private bytes or a pass."""

    __tablename__ = "screening_private_package_registrations"

    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    pair_inventory_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    clean_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    clean_attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    clean_artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    clean_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    runner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    registrar_actor: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["clean_agent_id"], ["agents.agent_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["clean_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
        ),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"sppr_{name}_check")
            for name in (
                "artifact_sha256",
                "image_sha256",
                "profile_sha256",
                "manifest_sha256",
                "pair_inventory_sha256",
                "clean_artifact_sha256",
                "clean_image_sha256",
            )
        ),
        CheckConstraint(
            "length(runner_hotkey) BETWEEN 1 AND 120", name="sppr_runner_check"
        ),
        CheckConstraint(
            "length(registrar_actor) BETWEEN 1 AND 120", name="sppr_actor_check"
        ),
    )


class V13GroupPackageRegistration(Base):
    """Append-only digest registration for one private generation group role.

    Unlike legacy attempt-keyed rows, a reusable clean attempt may have one
    separate sealed package for each target-specific generation group.
    """

    __tablename__ = "v13_group_package_registrations"

    group_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True)
    generation_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    pair_inventory_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    registrar_actor: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id"],
            ["v13_private_generation_groups.group_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("role IN ('target', 'known_benign')", name="v13gpr_role_check"),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"v13gpr_{name}_check")
            for name in (
                "generation_receipt_sha256",
                "manifest_sha256",
                "pair_inventory_sha256",
            )
        ),
        CheckConstraint(
            "length(registrar_actor) BETWEEN 1 AND 120", name="v13gpr_actor_check"
        ),
    )


class ScreeningVerificationReplay(Base):
    """Independent, report-only replay of one pinned source-review artifact.

    A replay never changes the source screening attempt, quarantine, or agent
    lifecycle. Its receipts are deliberately separate from attempt-time ones.
    """

    __tablename__ = "screening_verification_replays"

    replay_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    quarantine_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    source_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # A pre-build hold normally has no screened image. A claimed independent
    # worker may upload one to this replay's own immutable object key; it is
    # never attached to Agent or represented as the original attempt's image.
    image_upload_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    image_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    image_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_staging_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    image_verified_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    image_verified_storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    worker_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    process_key_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_deadline: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    lease_started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    lease_renewals: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("request_id", name="svrp_request_id_key"),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["quarantine_id"],
            ["screening_quarantines.quarantine_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["image_upload_id"],
            ["screened_image_uploads.image_upload_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["process_key_sha256"], ["screener_replay_process_keys.key_sha256"]
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'", name="svrp_artifact_sha_check"
        ),
        CheckConstraint(
            "image_sha256 IS NULL OR image_sha256 ~ '^[0-9a-f]{64}$'",
            name="svrp_image_sha_check",
        ),
        CheckConstraint(
            "(image_sha256 IS NULL AND image_size_bytes IS NULL AND image_id IS NULL "
            "AND image_verified_at IS NULL) OR "
            "(image_sha256 IS NOT NULL AND image_size_bytes > 0 "
            "AND image_id IS NOT NULL)",
            name="svrp_image_metadata_check",
        ),
        CheckConstraint(
            "image_upload_id IS NOT NULL OR image_verified_at IS NULL OR "
            "image_verified_storage_key IS NOT NULL",
            name="svrp_verified_storage_key_check",
        ),
        CheckConstraint("policy_version = 13", name="svrp_policy_check"),
        CheckConstraint(
            "status IN ('queued', 'running', 'reported', 'failed')",
            name="svrp_status_check",
        ),
        CheckConstraint(
            "lease_renewals BETWEEN 0 AND 8", name="svrp_lease_renewals_check"
        ),
        Index(
            "svrp_one_active_source_idx",
            "agent_id",
            "source_attempt_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
        Index("svrp_claim_idx", "status", "created_at"),
    )


class ScreeningVerificationReplayReceipt(Base):
    """Append-only report-only observation tied to one independent replay."""

    __tablename__ = "screening_verification_replay_receipts"

    receipt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    replay_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    check_code: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    worker_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["replay_id"],
            ["screening_verification_replays.replay_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("length(evidence_sha256) = 64", name="svrr_evidence_sha_check"),
        CheckConstraint(
            "length(check_code) BETWEEN 1 AND 64", name="svrr_check_code_check"
        ),
        Index("svrr_replay_code_idx", "replay_id", "check_code", unique=True),
    )


class ScreeningVerificationReplaySignedObservation(Base):
    """Authenticated replay claim, still unverified and report-only."""

    __tablename__ = "screening_verification_replay_signed_observations"

    observation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    replay_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    check_code: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    runner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["replay_id"],
            ["screening_verification_replays.replay_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("length(check_code) BETWEEN 1 AND 64", name="svrso_check_code"),
        CheckConstraint(
            "status IN ('passed', 'failed', 'inconclusive')", name="svrso_status"
        ),
        CheckConstraint("length(evidence_sha256) = 64", name="svrso_evidence_sha"),
        CheckConstraint("length(runner_hotkey) BETWEEN 1 AND 120", name="svrso_runner"),
        CheckConstraint("length(signature) = 128", name="svrso_signature"),
        Index("svrso_replay_check_idx", "replay_id", "check_code", unique=True),
    )


class V13ReplayPrivateGenerationGroup(Base):
    """Pre-randomness two-role commitment to a replay's verified image."""

    __tablename__ = "v13_replay_private_generation_groups"

    group_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    replay_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    target_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    target_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    target_artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    target_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    control_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    control_artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    approval_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    approval_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    target_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    control_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["replay_id"],
            ["screening_verification_replays.replay_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["target_agent_id"], ["agents.agent_id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["target_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["control_agent_id"], ["agents.agent_id"], ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["control_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["approval_id"],
            ["v13_known_benign_control_approvals.approval_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("replay_id", name="v13rpg_replay_key"),
        CheckConstraint(
            "target_agent_id <> control_agent_id", name="v13rpg_distinct_agents"
        ),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"v13rpg_{name}_check")
            for name in (
                "target_artifact_sha256",
                "target_image_sha256",
                "control_artifact_sha256",
                "control_image_sha256",
                "approval_receipt_sha256",
                "profile_sha256",
                "target_receipt_sha256",
                "control_receipt_sha256",
            )
        ),
        CheckConstraint("length(actor) BETWEEN 1 AND 120", name="v13rpg_actor"),
    )


class V13ReplayGroupPackageRegistration(Base):
    """Digest-only sealed package for one replay generation role."""

    __tablename__ = "v13_replay_group_package_registrations"

    group_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True)
    generation_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    pair_inventory_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    registrar_actor: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id"],
            ["v13_replay_private_generation_groups.group_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("role IN ('target', 'known_benign')", name="v13rgp_role"),
        *(
            CheckConstraint(f"length({name}) = 64", name=f"v13rgp_{name}")
            for name in (
                "generation_receipt_sha256",
                "manifest_sha256",
                "pair_inventory_sha256",
            )
        ),
        CheckConstraint(
            "length(registrar_actor) BETWEEN 1 AND 120", name="v13rgp_actor"
        ),
    )


class ScreeningVerificationReplayPrivateReceipt(Base):
    """Append-only authenticated report; policy verification remains separate."""

    __tablename__ = "screening_verification_replay_private_receipts"

    replay_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    group_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    runner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    report: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["replay_id"],
            ["screening_verification_replays.replay_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["group_id"],
            ["v13_replay_private_generation_groups.group_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(receipt_sha256) = 64", name="svrpr_receipt_sha"),
        CheckConstraint("length(runner_hotkey) BETWEEN 1 AND 120", name="svrpr_runner"),
        CheckConstraint("length(signature) = 128", name="svrpr_signature"),
    )


class AthReview(Base):
    """Durable, immutable-evidence audit record for an ATH copy hold."""

    __tablename__ = "ath_reviews"

    review_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    reopened_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    original_duplicate_of: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    original_reason: Mapped[str | None] = mapped_column(Text)
    original_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    original_evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    algorithm_provenance: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["original_duplicate_of"], ["agents.agent_id"], ondelete="RESTRICT"
        ),
        UniqueConstraint("agent_id", name="ath_reviews_agent_id_key"),
        CheckConstraint(
            "status IN ('pending', 'resolved')", name="ath_reviews_status_check"
        ),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('clear', 'reject')",
            name="ath_reviews_resolution_check",
        ),
        CheckConstraint(
            "(status = 'pending' AND resolved_at IS NULL AND resolved_by IS NULL "
            "AND resolution IS NULL AND resolution_reason IS NULL) OR "
            "(status = 'resolved' AND resolved_at IS NOT NULL "
            "AND resolved_by IS NOT NULL "
            "AND length(trim(resolved_by)) BETWEEN 1 AND 120 "
            "AND resolution IS NOT NULL "
            "AND resolution IN ('clear', 'reject') "
            "AND resolution_reason IS NOT NULL "
            "AND length(trim(resolution_reason)) >= 3)",
            name="ath_reviews_lifecycle_check",
        ),
        Index("ath_reviews_status_opened_idx", "status", "opened_at", "review_id"),
    )


class AthReviewAction(Base):
    """Append-only operator lifecycle history for an ATH review."""

    __tablename__ = "ath_review_actions"

    action_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    review_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["review_id"], ["ath_reviews.review_id"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "action IN ('reopen', 'clear', 'reject')",
            name="ath_review_actions_action_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 3",
            name="ath_review_actions_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="ath_review_actions_actor_check",
        ),
        Index(
            "ath_review_actions_review_created_idx",
            "review_id",
            "created_at",
            "action_id",
        ),
    )


class CopyCourtSettingsRevision(Base):
    """Append-only, operator-audited copy-hold triage court settings."""

    __tablename__ = "copy_court_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(checksum) = 64",
            name="copy_court_settings_checksum_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="copy_court_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="copy_court_settings_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="copy_court_settings_parent_key",
        ),
    )


class AthCopyCourtRecommendation(Base):
    """Non-authoritative triage recommendation for one copy-kind ATH hold.

    Written by the platform copy-hold court while it runs in shadow mode: the
    verdict, its class, and the evidence behind it, recorded without touching
    agent status or the review's resolution. An operator resolution (clear or
    reject through ``resolve_copy_review``) stays the only state change; an
    enforce-mode court cites the recommendation id in its resolution reason so
    the append-only ``AthReviewAction`` chain shows the court basis.
    """

    __tablename__ = "ath_copy_court_recommendations"

    recommendation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    review_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    hold_class: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Engine that produced the verdict (``rules-v1`` resubmission rules,
    # ``family-diff-v3`` near-duplicate attribution). Part of the unique key,
    # so an improved engine re-triages a hold under the same settings.
    triage_revision: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'rules-v1'")
    )
    # Enforce-mode outcome: ``{"status": "applied"|"skipped", "detail", ...}``.
    application: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["review_id"], ["ath_reviews.review_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["settings_revision"],
            ["copy_court_settings_revisions.revision"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "verdict IN ('clear', 'reject', 'escalate')",
            name="ath_copy_court_recommendations_verdict_check",
        ),
        CheckConstraint(
            "hold_class IN ('near_duplicate', "
            "'rejected_resubmission_byte_identical', "
            "'rejected_resubmission_repack', "
            "'rejected_resubmission_cross_miner', 'unknown')",
            name="ath_copy_court_recommendations_hold_class_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 3",
            name="ath_copy_court_recommendations_reason_check",
        ),
        CheckConstraint(
            "length(settings_checksum) = 64",
            name="ath_copy_court_recommendations_checksum_check",
        ),
        CheckConstraint(
            "(model IS NULL AND prompt_revision IS NULL) OR "
            "(model IS NOT NULL AND prompt_revision IS NOT NULL)",
            name="ath_copy_court_recommendations_model_pair_check",
        ),
        UniqueConstraint(
            "review_id",
            "settings_revision",
            "triage_revision",
            name="ath_copy_court_recommendations_review_triage_key",
        ),
        CheckConstraint(
            "length(trim(triage_revision)) BETWEEN 1 AND 64",
            name="ath_copy_court_recommendations_triage_revision_check",
        ),
        Index(
            "ath_copy_court_recommendations_agent_idx",
            "agent_id",
            "created_at",
        ),
        Index("ath_copy_court_recommendations_created_idx", "created_at"),
    )


class ScreeningRetryOverride(Base):
    """Append-only operator grant that waives one failed attempt's backoff."""

    __tablename__ = "screening_retry_overrides"

    override_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    expected_score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    force_full_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    review_settings_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["review_settings_revision"],
            ["screener_review_settings_revisions.revision"],
            ondelete="RESTRICT",
            name="screening_retry_overrides_review_settings_revision_fkey",
        ),
        UniqueConstraint("attempt_id", name="screening_retry_overrides_attempt_key"),
        CheckConstraint(
            "length(artifact_sha256) = 64",
            name="screening_retry_overrides_sha_length_check",
        ),
        CheckConstraint(
            "expected_score_count >= 0",
            name="screening_retry_overrides_score_count_check",
        ),
        CheckConstraint(
            "review_settings_revision IS NULL OR force_full_review",
            name="screening_retry_overrides_review_settings_full_review_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="screening_retry_overrides_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="screening_retry_overrides_actor_check",
        ),
        Index(
            "screening_retry_overrides_agent_created_idx",
            "agent_id",
            "created_at",
            "override_id",
        ),
    )


class ScreeningQuarantine(Base):
    """Append-only quarantine decision plus its operator resolution."""

    __tablename__ = "screening_quarantines"

    quarantine_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    manifest_digest: Mapped[str] = mapped_column(Text, nullable=False)
    finding_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    review_audit_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Digest of the signed, public-safe reviewer budget audit."""

    review_audit: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Typed reviewer budget/accounting audit; never source or prompt content."""

    review_notes_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Digest of the signed, bounded source-review note ledger."""

    review_notes: Mapped[list | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Typed, public-safe source-review notes; never source or prompt content."""

    evidence: Mapped[list | None] = mapped_column(_JSON_VARIANT, nullable=True)
    """Bounded public-safe policy evidence trail (module, code, summary,
    digest) shipped by the screener on quarantine. Display data for the
    operator console; the signed verdict binds only the digests. Null for
    rows written before the review payloads landed."""

    finding: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    """Bounded source-review finding (risk, confidence, categories, flagged
    path/line evidence, summary). Its canonical JSON hashes to
    ``finding_digest``, which the verdict signature covers, so this payload is
    verifiable end to end. Null before the review payloads landed and for
    quarantines with no source-review finding."""

    court_diagnostic: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Sanitized automated-court failure trace: error class, stage, provider
    status, elapsed time, and token counts. No source, prompt, credentials, or
    model text. Null when the court did not fail this way and on rows written
    before the trace existed."""
    court_completion_receipt: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Append-only text-free timing and attribution from a completed L4 run.
    Null for historical rows and for runs that did not complete."""

    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    resolved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("attempt_id", name="screening_quarantines_attempt_id_key"),
        CheckConstraint(
            "policy_version > 0", name="screening_quarantines_policy_check"
        ),
        # The three digest/reason-code formats below are declared inline on the
        # columns by 2026_07_14_add_screening_quarantines.py, so Postgres named
        # them itself and `models.py` never carried them. Production has always
        # enforced all three; declaring them here is what lets a test see the
        # schema production actually has.
        CheckConstraint(
            "manifest_digest ~ '^[0-9a-f]{64}$'",
            name="screening_quarantines_manifest_digest_check",
        ),
        CheckConstraint(
            "finding_digest IS NULL OR finding_digest ~ '^[0-9a-f]{64}$'",
            name="screening_quarantines_finding_digest_check",
        ),
        CheckConstraint(
            "review_audit_digest IS NULL OR review_audit_digest ~ '^[0-9a-f]{64}$'",
            name="screening_quarantines_review_audit_digest_check",
        ),
        CheckConstraint(
            "(review_audit IS NULL) = (review_audit_digest IS NULL)",
            name="screening_quarantines_review_audit_pair_check",
        ),
        CheckConstraint(
            "review_notes_digest IS NULL OR review_notes_digest ~ '^[0-9a-f]{64}$'",
            name="screening_quarantines_review_notes_digest_check",
        ),
        CheckConstraint(
            "(review_notes IS NULL) = (review_notes_digest IS NULL)",
            name="screening_quarantines_review_notes_pair_check",
        ),
        CheckConstraint(
            "reason_code ~ '^[a-z0-9][a-z0-9-]{0,63}$'",
            name="screening_quarantines_reason_code_check",
        ),
        CheckConstraint(
            "status IN ('active', 'resolved')",
            name="screening_quarantines_status_check",
        ),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('release', 'rescreen', 'reject')",
            name="screening_quarantines_resolution_check",
        ),
        Index(
            "screening_quarantines_one_active_agent_idx",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index("screening_quarantines_created_idx", "created_at"),
        # Miner-history lookups (all quarantines for one agent, any status).
        Index("screening_quarantines_agent_idx", "agent_id"),
    )


class ScreeningQuarantineResolution(Base):
    """Append-only operator action history for a screening quarantine."""

    __tablename__ = "screening_quarantine_resolutions"

    resolution_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    quarantine_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    resolution: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["quarantine_id"],
            ["screening_quarantines.quarantine_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "resolution IN ('release', 'rescreen', 'reject')",
            name="screening_quarantine_resolutions_resolution_check",
        ),
        Index(
            "screening_quarantine_resolutions_quarantine_created_idx",
            "quarantine_id",
            "created_at",
        ),
    )


class ScreeningReviewEvent(Base):
    """Immutable snapshot of an accepted automated review or operator ruling."""

    __tablename__ = "screening_review_events"

    event_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    quarantine_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    resolution_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    previous_event_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    event_kind: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer_model: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    effective_decision: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    prior_agent_status: Mapped[str] = mapped_column(Text, nullable=False)
    next_agent_status: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["previous_event_id"],
            ["screening_review_events.event_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("event_kind IN ('automated', 'manual')", name="sre_kind_check"),
        CheckConstraint("length(artifact_sha256) = 64", name="sre_sha_check"),
        CheckConstraint("policy_version > 0", name="sre_policy_check"),
        CheckConstraint(
            "effective_decision IN ('reject', 'hold', 'pass', "
            "'provisional_admission', 'no_change', 'release', 'rescreen')",
            name="sre_decision_check",
        ),
        CheckConstraint("length(trim(actor)) > 0", name="sre_actor_check"),
        Index(
            "sre_automated_attempt_key",
            "attempt_id",
            unique=True,
            postgresql_where=text("event_kind = 'automated'"),
            sqlite_where=text("event_kind = 'automated'"),
        ),
        UniqueConstraint("resolution_id", name="sre_resolution_key"),
        Index("sre_agent_created_idx", "agent_id", "created_at", "event_id"),
        Index("sre_created_idx", "created_at", "event_id"),
    )


class ScreeningDispute(Base):
    """One miner-authenticated appeal: of a rejected screening decision
    (``kind = 'screening'``) or of cited bench v13+ gate notes on a scored
    submission (``kind = 'gate_notes'``). One per submission either way."""

    __tablename__ = "screening_disputes"

    dispute_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    quarantine_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """The rejected quarantine a ``screening`` dispute appeals; ``NULL`` for a
    ``gate_notes`` dispute, which appeals accepted-score evidence instead."""

    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="screening")
    """``screening`` | ``gate_notes``. Decides what a resolution does: releasing
    a ``screening`` dispute returns the submission to evaluation; resolving a
    ``gate_notes`` dispute only records the operator's verdict on the cited
    notes and never changes the agent's status or scores."""

    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    resolved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    gate_note_ids: Mapped[list | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Bench v13+ gate note ids the miner contested with this dispute.

    Each id re-derives from the submission's own accepted scores
    (:func:`ditto.api_server.gate_evidence.gate_note_id`), so the appeal points
    at exact per-case verdicts an operator can read back through the owner
    projection. ``NULL`` for a dispute that cites none.
    """

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["quarantine_id"],
            ["screening_quarantines.quarantine_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("agent_id", name="screening_disputes_agent_id_key"),
        UniqueConstraint("quarantine_id", name="screening_disputes_quarantine_id_key"),
        CheckConstraint(
            "length(message) BETWEEN 20 AND 1000",
            name="screening_disputes_message_length_check",
        ),
        CheckConstraint(
            "status IN ('pending', 'resolved')",
            name="screening_disputes_status_check",
        ),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('release', 'uphold')",
            name="screening_disputes_resolution_check",
        ),
        CheckConstraint(
            "kind IN ('screening', 'gate_notes')",
            name="screening_disputes_kind_check",
        ),
        # A screening dispute always names the rejected quarantine it appeals;
        # a gate-notes dispute always names the notes it contests.
        CheckConstraint(
            "kind <> 'screening' OR quarantine_id IS NOT NULL",
            name="screening_disputes_screening_quarantine_check",
        ),
        CheckConstraint(
            "kind <> 'gate_notes' OR gate_note_ids IS NOT NULL",
            name="screening_disputes_gate_notes_cited_check",
        ),
        Index("screening_disputes_status_created_idx", "status", "created_at"),
    )


class EvaluationPayment(Base):
    """One row of the ``evaluation_payments`` table.

    The composite primary key ``(block_hash, extrinsic_index)`` is the
    replay-protection mechanism: the same on-chain payment proof cannot
    be inserted twice. An assigned row has ``agent_id`` set; a payment made for
    an accidental byte-identical upload instead has ``credit_for_agent_id`` set
    until it is atomically consumed by a different artifact. The XOR constraint
    makes those states exclusive. ``UNIQUE (agent_id)`` preserves one payment
    per evaluated upload, while the composite FK on ``(agent_id, miner_hotkey)``
    documents the ownership invariant in DDL.
    """

    __tablename__ = "evaluation_payments"

    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    """Hash of the block containing the payment extrinsic. PK part 1."""

    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    """Zero-based index of the extrinsic within the block. PK part 2."""

    agent_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    """FK to ``agents.agent_id`` when the payment has funded an evaluation.

    ``NULL`` means the payment is a reusable credit created after an accidental
    byte-identical upload. The proof remains replay-protected by this row and is
    atomically assigned when the miner submits a different artifact.
    """

    credit_for_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Earlier same-owner agent whose identical artifact created this credit."""

    credit_origin: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Why this proof became a credit. ``None``: a byte-identical upload (and
    every row before SN-485). ``readmission``: a paid readmission of
    ``credit_for_agent_id`` was refused after payment; such a credit stays
    spendable for 30 days. Kept after an upload spends the credit; a
    readmission that spends it moves the proof to ``readmission_payments``,
    whose ``credit_audit`` keeps this origin. ``operator_grant``: an operator
    gave the owner of ``credit_for_agent_id`` one free upload (see
    :class:`UploadCreditGrant`); no TAO moved, so ``amount_rao`` is 0, the block
    hash is a reference and not a chain block, and fee reports skip the row."""

    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Signer hotkey on the payment extrinsic. FK-bound to ``agents.miner_hotkey``."""

    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Coldkey that owns the hotkey at payment time. Snapshot for audit."""

    amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Payment amount in rao (1 TAO = 1e9 rao). 0 only for an operator grant."""

    accepted_under_legacy_fee_amnesty: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    """Whether a pre-cutover reservation accepted its finalized legacy amount."""

    tao_usd_rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    """TAO/USD oracle rate used at verification; null only for legacy rows."""

    dest_address: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 address that received the payment."""

    timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """On-chain block timestamp."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """Row insertion timestamp."""

    __table_args__ = (
        PrimaryKeyConstraint(
            "block_hash", "extrinsic_index", name="evaluation_payments_pkey"
        ),
        UniqueConstraint("agent_id", name="evaluation_payments_agent_id_key"),
        ForeignKeyConstraint(
            ["agent_id", "miner_hotkey"],
            ["agents.agent_id", "agents.miner_hotkey"],
            ondelete="RESTRICT",
            name="evaluation_payments_agent_id_miner_hotkey_fkey",
        ),
        ForeignKeyConstraint(
            ["credit_for_agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="evaluation_payments_credit_for_agent_id_fkey",
        ),
        CheckConstraint(
            "(agent_id IS NOT NULL) <> (credit_for_agent_id IS NOT NULL)",
            name="evaluation_payments_assignment_xor_credit",
        ),
        CheckConstraint(
            "credit_origin IS NULL OR credit_origin IN "
            "('readmission', 'operator_grant')",
            name="evaluation_payments_credit_origin_check",
        ),
        CheckConstraint(
            "CASE WHEN credit_origin = 'operator_grant' THEN amount_rao = 0 "
            "ELSE amount_rao > 0 END",
            name="evaluation_payments_amount_rao_check",
        ),
        CheckConstraint(
            "tao_usd_rate IS NULL OR tao_usd_rate > 0",
            name="evaluation_payments_tao_usd_rate_positive",
        ),
        CheckConstraint(
            "extrinsic_index >= 0",
            name="evaluation_payments_extrinsic_index_check",
        ),
        Index("evaluation_payments_miner_hotkey_idx", "miner_hotkey"),
        # Operator submission search by payment-time owner.
        Index("evaluation_payments_miner_coldkey_idx", "miner_coldkey"),
        Index(
            "evaluation_payments_available_credit_idx",
            "miner_hotkey",
            postgresql_where=text("agent_id IS NULL"),
        ),
    )


class UploadCreditGrant(Base):
    """One free upload an operator gave the owner of an earlier upload.

    The primary key is the original upload, so the database refuses a second
    grant for it. The spendable credit is the ``evaluation_payments`` row with
    the same ``(block_hash, extrinsic_index)``, written in the same transaction.
    A trigger makes this table append-only: it is the audit record of who gave
    what, to whom, and why.
    """

    __tablename__ = "upload_credit_grants"

    original_agent_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    """The credit's reference. Shaped like a block hash, but not a chain block."""
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """The hotkey of the original upload."""
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Payment-time owner of the original upload. The credit is theirs: any
    registered hotkey they own on chain can spend it."""
    original_amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Fee the original upload paid."""
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    granted_by: Mapped[str] = mapped_column(Text, nullable=False)
    operator_proof: Mapped[str] = mapped_column(Text, nullable=False)
    """Whether ``granted_by`` was proved: the operator proof outcome."""
    granted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "block_hash", "extrinsic_index", name="upload_credit_grants_proof_key"
        ),
        ForeignKeyConstraint(
            ["original_agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="upload_credit_grants_original_agent_id_fkey",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="upload_credit_grants_reason_check"
        ),
        CheckConstraint(
            "length(trim(granted_by)) > 0",
            name="upload_credit_grants_granted_by_check",
        ),
        CheckConstraint(
            "operator_proof IN "
            "('verified', 'missing', 'invalid', 'unavailable', "
            "'automated_sla_policy')",
            name="upload_credit_grants_operator_proof_check",
        ),
        CheckConstraint(
            "original_amount_rao >= 0",
            name="upload_credit_grants_original_amount_rao_check",
        ),
        Index(
            "upload_credit_grants_coldkey_granted_idx",
            "miner_coldkey",
            "granted_at",
        ),
        Index(
            "upload_credit_grants_granted_by_at_idx",
            "granted_by",
            "granted_at",
        ),
    )


class CodingCapabilityCertification(Base):
    """One immutable validator-signed shadow coding capability receipt.

    Rows are append-only and never participate in score aggregation or weights.
    Active certification is derived at read time from the exact agent/source
    artifact, screened-image digest, ``certified`` status, expiry, and a
    settlement binding written only after terminal canary-ledger verification.
    """

    __tablename__ = "coding_capability_certifications"

    certification_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    # Set only after Platform locks and verifies the claimed lease's terminal
    # canary settlement ledger in the same transaction as this immutable row.
    # Legacy receipts intentionally remain NULL and are not active authority.
    settlement_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    settlement_inference_grant_sha256: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    settlement_provider_receipt_set_sha256: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    certification_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    failure_stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    certification_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    canary_manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    transcript_object_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    frozen_submission_object_key: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    receipt: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="coding_certifications_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["lease_id"],
            ["coding_certification_leases.lease_id"],
            ondelete="RESTRICT",
            name="coding_certifications_lease_fkey",
        ),
        UniqueConstraint(
            "agent_id",
            "validator_hotkey",
            "coding_contract_version",
            "certification_id",
            name="coding_certifications_identity_key",
        ),
        Index(
            "coding_certifications_lease_key",
            "lease_id",
            unique=True,
            postgresql_where=text("lease_id IS NOT NULL"),
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_certifications_artifact_sha_check",
        ),
        CheckConstraint(
            "screened_image_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_certifications_image_sha_check",
        ),
        CheckConstraint(
            "certification_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_certifications_receipt_sha_check",
        ),
        CheckConstraint(
            "canary_manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_certifications_canary_sha_check",
        ),
        CheckConstraint(
            "signature ~ '^[0-9a-f]{128}$'",
            name="coding_certifications_signature_check",
        ),
        CheckConstraint(
            "coding_contract_version > 0 AND bench_version > 0",
            name="coding_certifications_versions_positive",
        ),
        CheckConstraint(
            "status IN ('unsupported', 'failed', 'certified')",
            name="coding_certifications_status_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_certifications_weight_ineligible",
        ),
        CheckConstraint(
            "expires_at > issued_at AND expires_at <= issued_at + interval '24 hours'",
            name="coding_certifications_expiry_check",
        ),
        CheckConstraint(
            "((status = 'certified' AND failure_stage IS NULL "
            "AND failure_code IS NULL) "
            "OR (status <> 'certified' AND failure_stage IS NOT NULL "
            "AND failure_code IS NOT NULL))",
            name="coding_certifications_failure_shape",
        ),
        CheckConstraint(
            "transcript_object_key IS NULL "
            "OR transcript_object_key ~ '^sha256/[0-9a-f]{64}$'",
            name="coding_certifications_transcript_key_check",
        ),
        CheckConstraint(
            "frozen_submission_object_key IS NULL "
            "OR frozen_submission_object_key ~ '^sha256/[0-9a-f]{64}$'",
            name="coding_certifications_frozen_key_check",
        ),
        CheckConstraint(
            "status <> 'certified' OR (transcript_object_key IS NOT NULL "
            "AND frozen_submission_object_key IS NOT NULL)",
            name="coding_certifications_certified_artifacts",
        ),
        CheckConstraint(
            "((settlement_generation IS NULL "
            "AND settlement_inference_grant_sha256 IS NULL "
            "AND settlement_provider_receipt_set_sha256 IS NULL) "
            "OR (settlement_generation BETWEEN 1 AND 2147483647 "
            "AND settlement_inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND settlement_provider_receipt_set_sha256 ~ '^[0-9a-f]{64}$'))",
            name="coding_certifications_settlement_binding_check",
        ),
        Index(
            "coding_certifications_agent_created_idx",
            "agent_id",
            "created_at",
        ),
        Index(
            "coding_certifications_active_idx",
            "agent_id",
            "expires_at",
            "validator_hotkey",
            postgresql_where=text("status = 'certified'"),
        ),
    )


class CodingCertificationLease(Base):
    """One shadow public-canary lease minted from current core qualification."""

    __tablename__ = "coding_certification_leases"

    lease_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_id: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_ref: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_upload_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    core_qualification_observation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    core_qualification_policy_checksum: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    canary_manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    runner_plan_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    grader_plan_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    resource_profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    inference_policy_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    aborted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    authority: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="coding_certification_leases_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["core_qualification_observation_id"],
            ["core_qualification_observations.observation_id"],
            ondelete="RESTRICT",
            name="coding_certification_leases_observation_fkey",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND core_qualification_policy_checksum ~ '^[0-9a-f]{64}$' "
            "AND canary_manifest_sha256 ~ '^[0-9a-f]{64}$' "
            "AND runner_plan_sha256 ~ '^[0-9a-f]{64}$' "
            "AND grader_plan_sha256 ~ '^[0-9a-f]{64}$' "
            "AND resource_profile_sha256 ~ '^[0-9a-f]{64}$' "
            "AND inference_policy_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_certification_leases_sha_check",
        ),
        CheckConstraint(
            "validator_hotkey ~ '^[1-9A-HJ-NP-Za-km-z]{47,48}$'",
            name="coding_certification_leases_hotkey_check",
        ),
        CheckConstraint(
            "coding_contract_version = 1 AND bench_version >= 7",
            name="coding_certification_leases_version_check",
        ),
        CheckConstraint(
            "status IN ('issued', 'claimed', 'aborted', 'expired')",
            name="coding_certification_leases_status_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_certification_leases_weight_ineligible",
        ),
        CheckConstraint(
            "issued_at < deadline AND deadline <= issued_at + interval '30 minutes'",
            name="coding_certification_leases_deadline_check",
        ),
        CheckConstraint(
            "octet_length(screened_image_id) BETWEEN 1 AND 256 "
            "AND octet_length(screened_image_ref) BETWEEN 1 AND 512 "
            "AND screened_image_id !~ '[[:space:][:cntrl:]]' "
            "AND screened_image_ref !~ '[[:cntrl:]]'",
            name="coding_certification_leases_image_identity_check",
        ),
        CheckConstraint(
            "(status = 'issued' AND claimed_at IS NULL AND aborted_at IS NULL) "
            "OR (status = 'claimed' AND claimed_at IS NOT NULL "
            "AND claimed_at >= issued_at AND claimed_at < deadline "
            "AND aborted_at IS NULL) "
            "OR (status = 'aborted' AND aborted_at IS NOT NULL "
            "AND aborted_at >= issued_at AND claimed_at IS NULL) "
            "OR (status = 'expired' AND claimed_at IS NULL AND aborted_at IS NULL)",
            name="coding_certification_leases_lifecycle_check",
        ),
        Index(
            "coding_certification_leases_inflight_idx",
            "agent_id",
            "artifact_sha256",
            "screened_image_sha256",
            "bench_version",
            "coding_contract_version",
            unique=True,
            postgresql_where=text("status IN ('issued', 'claimed')"),
        ),
        Index(
            "coding_certification_leases_validator_deadline_idx",
            "validator_hotkey",
            "deadline",
        ),
    )


class CoreQualificationPolicyRevision(Base):
    """Append-only, benchmark-scoped shadow core qualification policy."""

    __tablename__ = "core_qualification_policy_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    enter_composite: Mapped[float] = mapped_column(Float, nullable=False)
    enter_tool_mean: Mapped[float] = mapped_column(Float, nullable=False)
    enter_memory_mean: Mapped[float] = mapped_column(Float, nullable=False)
    exit_composite: Mapped[float] = mapped_column(Float, nullable=False)
    exit_tool_mean: Mapped[float] = mapped_column(Float, nullable=False)
    exit_memory_mean: Mapped[float] = mapped_column(Float, nullable=False)
    enter_observations: Mapped[int] = mapped_column(Integer, nullable=False)
    exit_observations: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "bench_version >= 7 AND parent_revision >= 0",
            name="core_qualification_policy_identity_check",
        ),
        CheckConstraint(
            "enter_composite BETWEEN 0 AND 1 "
            "AND enter_tool_mean BETWEEN 0 AND 1 "
            "AND enter_memory_mean BETWEEN 0 AND 1 "
            "AND exit_composite BETWEEN 0 AND 1 "
            "AND exit_tool_mean BETWEEN 0 AND 1 "
            "AND exit_memory_mean BETWEEN 0 AND 1",
            name="core_qualification_policy_score_range_check",
        ),
        CheckConstraint(
            "exit_composite <= enter_composite "
            "AND exit_tool_mean <= enter_tool_mean "
            "AND exit_memory_mean <= enter_memory_mean",
            name="core_qualification_policy_hysteresis_check",
        ),
        CheckConstraint(
            "enter_observations BETWEEN 1 AND 20 "
            "AND exit_observations BETWEEN 1 AND 20",
            name="core_qualification_policy_streak_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="core_qualification_policy_weight_ineligible",
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$'",
            name="core_qualification_policy_checksum_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="core_qualification_policy_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="core_qualification_policy_actor_check",
        ),
        UniqueConstraint(
            "bench_version",
            "parent_revision",
            name="core_qualification_policy_parent_key",
        ),
        UniqueConstraint(
            "revision",
            "bench_version",
            "checksum",
            name="core_qualification_policy_binding_key",
        ),
        Index(
            "core_qualification_policy_bench_revision_idx",
            "bench_version",
            "revision",
            unique=True,
        ),
    )


class CoreQualificationObservation(Base):
    """One immutable score-snapshot transition under a shadow policy."""

    __tablename__ = "core_qualification_observations"

    sequence: Mapped[int] = mapped_column(
        BigInteger,
        Identity(),
        nullable=False,
        unique=True,
    )
    observation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    score_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    full_size: Mapped[bool] = mapped_column(Boolean, nullable=False)
    complete_wave: Mapped[bool] = mapped_column(Boolean, nullable=False)
    score_evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    median_composite: Mapped[float] = mapped_column(Float, nullable=False)
    median_tool_mean: Mapped[float] = mapped_column(Float, nullable=False)
    median_memory_mean: Mapped[float] = mapped_column(Float, nullable=False)
    entry_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    retention_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    qualified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    enter_streak: Mapped[int] = mapped_column(Integer, nullable=False)
    exit_streak: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="core_qualification_observations_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["policy_revision", "bench_version", "policy_checksum"],
            [
                "core_qualification_policy_revisions.revision",
                "core_qualification_policy_revisions.bench_version",
                "core_qualification_policy_revisions.checksum",
            ],
            ondelete="RESTRICT",
            name="core_qualification_observations_policy_fkey",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND policy_checksum ~ '^[0-9a-f]{64}$' "
            "AND score_evidence_sha256 ~ '^[0-9a-f]{64}$'",
            name="core_qualification_observations_hashes_check",
        ),
        CheckConstraint(
            "bench_version >= 7 AND score_count >= 3",
            name="core_qualification_observations_score_count_check",
        ),
        CheckConstraint(
            "median_composite BETWEEN 0 AND 1 "
            "AND median_tool_mean BETWEEN 0 AND 1 "
            "AND median_memory_mean BETWEEN 0 AND 1",
            name="core_qualification_observations_score_range_check",
        ),
        CheckConstraint(
            "enter_streak BETWEEN 0 AND 20 AND exit_streak BETWEEN 0 AND 20",
            name="core_qualification_observations_streak_check",
        ),
        CheckConstraint(
            "decision IN ('partial_wave', 'below_entry', 'pending_entry', 'entered', "
            "'held', 'pending_exit', 'exited')",
            name="core_qualification_observations_decision_check",
        ),
        CheckConstraint(
            "(complete_wave = false AND decision = 'partial_wave') OR "
            "(complete_wave = true AND decision <> 'partial_wave')",
            name="core_qualification_observations_wave_shape_check",
        ),
        CheckConstraint(
            "decision = 'partial_wave' OR "
            "(qualified = true AND decision IN ('entered', 'held', 'pending_exit')) "
            "OR (qualified = false AND decision IN "
            "('below_entry', 'pending_entry', 'exited'))",
            name="core_qualification_observations_decision_state_check",
        ),
        CheckConstraint(
            "(source = 'score_commit' AND actor IS NULL AND reason IS NULL) OR "
            "(source = 'admin_refresh' AND length(trim(actor)) BETWEEN 1 AND 120 "
            "AND length(trim(reason)) >= 8)",
            name="core_qualification_observations_source_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="core_qualification_observations_weight_ineligible",
        ),
        UniqueConstraint(
            "agent_id",
            "artifact_sha256",
            "screened_image_sha256",
            "bench_version",
            "policy_revision",
            "score_evidence_sha256",
            name="core_qualification_observations_evidence_key",
        ),
        Index(
            "core_qualification_observations_agent_bench_sequence_idx",
            "agent_id",
            "bench_version",
            "sequence",
        ),
    )


class CodingCatalogRelease(Base):
    """One immutable curator-signed private catalog commitment."""

    __tablename__ = "coding_catalog_releases"

    release_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    catalog_merkle_root: Mapped[str] = mapped_column(Text, nullable=False)
    selection_derivation_id: Mapped[str] = mapped_column(Text, nullable=False)
    selection_chain_genesis_hash: Mapped[str] = mapped_column(Text, nullable=False)
    grader_contract_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    task_version_count: Mapped[int] = mapped_column(Integer, nullable=False)
    curator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    committed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    commitment_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    commitment: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "release_row_id",
            "corpus_release_id",
            name="coding_catalog_releases_row_corpus_key",
        ),
        UniqueConstraint(
            "release_row_id",
            "commitment_sha256",
            name="coding_catalog_releases_row_commitment_key",
        ),
        CheckConstraint(
            "coding_contract_version = 1 AND weight_eligible = false "
            "AND task_version_count BETWEEN 1 AND 1000000",
            name="coding_catalog_releases_contract_check",
        ),
        CheckConstraint(
            "catalog_merkle_root ~ '^[0-9a-f]{64}$' "
            "AND grader_contract_sha256 ~ '^[0-9a-f]{64}$' "
            "AND inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND commitment_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_catalog_releases_hashes_check",
        ),
        CheckConstraint(
            "selection_chain_genesis_hash ~ '^0x[0-9a-f]{64}$'",
            name="coding_catalog_releases_genesis_check",
        ),
        CheckConstraint(
            "curator_hotkey ~ '^[1-9A-HJ-NP-Za-km-z]{47,48}$' "
            "AND signature ~ '^[0-9a-f]{128}$'",
            name="coding_catalog_releases_signature_check",
        ),
        CheckConstraint(
            "octet_length(corpus_release_id) BETWEEN 1 AND 256 "
            "AND octet_length(selection_derivation_id) BETWEEN 1 AND 128 "
            "AND corpus_release_id !~ '[[:space:][:cntrl:]]' "
            "AND selection_derivation_id !~ '[[:space:][:cntrl:]]'",
            name="coding_catalog_releases_identifiers_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8 AND length(trim(actor)) BETWEEN 1 AND 120",
            name="coding_catalog_releases_audit_check",
        ),
        Index("coding_catalog_releases_created_idx", "created_at"),
    )


class CodingCatalogRetirement(Base):
    """One append-only terminal retirement for a catalog commitment."""

    __tablename__ = "coding_catalog_retirements"

    release_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    expected_commitment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    retired_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["release_row_id", "expected_commitment_sha256"],
            [
                "coding_catalog_releases.release_row_id",
                "coding_catalog_releases.commitment_sha256",
            ],
            ondelete="RESTRICT",
            name="coding_catalog_retirements_release_fkey",
        ),
        CheckConstraint(
            "expected_commitment_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_catalog_retirements_commitment_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8 AND length(trim(actor)) BETWEEN 1 AND 120",
            name="coding_catalog_retirements_audit_check",
        ),
    )


class CodingHostedAssignment(Base):
    """Approved, opaque hosted assignment with an irreversible start boundary."""

    __tablename__ = "coding_hosted_assignments"

    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    release_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    registration_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    assignment_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    authority: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    shadow_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    admitted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    admission_request_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    worker_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["release_row_id", "registration_sha256"],
            [
                "coding_private_v2_releases.release_row_id",
                "coding_private_v2_releases.registration_sha256",
            ],
            ondelete="RESTRICT",
            name="coding_hosted_assignments_release_fkey",
        ),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        CheckConstraint(
            "shadow_only = true AND weight_eligible = false",
            name="coding_hosted_assignments_shadow_check",
        ),
        CheckConstraint(
            "registration_sha256 ~ '^[0-9a-f]{64}$' "
            "AND artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND assignment_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_hosted_assignments_digests_check",
        ),
        CheckConstraint(
            "validator_hotkey ~ '^[1-9A-HJ-NP-Za-km-z]{47,48}$' "
            "AND length(trim(reason)) BETWEEN 8 AND 512 "
            "AND length(trim(actor)) BETWEEN 1 AND 120 "
            "AND jsonb_typeof(authority) = 'object' "
            "AND octet_length(authority::text) <= 16384",
            name="coding_hosted_assignments_authority_check",
        ),
        CheckConstraint(
            "expires_at > created_at "
            "AND (admitted_at IS NULL) = (admission_request_sha256 IS NULL) "
            "AND (admitted_at IS NULL OR (admitted_at >= created_at "
            "AND admission_request_sha256 ~ '^[0-9a-f]{64}$')) "
            "AND (started_at IS NULL) = (worker_id IS NULL) "
            "AND (started_at IS NULL OR (admitted_at IS NOT NULL "
            "AND started_at >= admitted_at))",
            name="coding_hosted_assignments_lifecycle_check",
        ),
    )


class CodingHostedPrivateTask(Base):
    """Private selected arm and irreversible object-access phase boundaries."""

    __tablename__ = "coding_hosted_private_tasks"

    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    selection_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    selection_authority: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    catalog_index: Mapped[int] = mapped_column(Integer, nullable=False)
    max_patch_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    authoring_grant_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    grading_grant_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    frozen_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    frozen_patch_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    frozen_patch_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    close_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_assignments.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "selection_sha256 ~ '^[0-9a-f]{64}$' AND catalog_index BETWEEN 0 AND 249 "
            "AND max_patch_bytes BETWEEN 1 AND 134217728 "
            "AND authoring_grant_id <> grading_grant_id "
            "AND authoring_grant_id <> '00000000-0000-0000-0000-000000000000'::uuid "
            "AND grading_grant_id <> '00000000-0000-0000-0000-000000000000'::uuid "
            "AND jsonb_typeof(selection_authority) = 'object' "
            "AND octet_length(selection_authority::text) <= 4096",
            name="coding_hosted_private_tasks_authority_check",
        ),
        CheckConstraint(
            "(frozen_at IS NULL) = (frozen_patch_sha256 IS NULL) "
            "AND (frozen_at IS NULL) = (frozen_patch_size IS NULL) "
            "AND (frozen_at IS NULL OR (frozen_at >= created_at "
            "AND frozen_patch_sha256 ~ '^[0-9a-f]{64}$' "
            "AND frozen_patch_size BETWEEN 0 AND max_patch_bytes)) "
            "AND (closed_at IS NULL) = (close_reason IS NULL) "
            "AND (closed_at IS NULL OR (closed_at >= created_at "
            "AND (frozen_at IS NULL OR closed_at >= frozen_at) "
            "AND close_reason IN ('completed','failed','aborted')))",
            name="coding_hosted_private_tasks_phase_check",
        ),
    )


class CodingHostedInferenceGrant(Base):
    """Native Platform-owned grant; not a validator ticket or provider bearer."""

    __tablename__ = "coding_hosted_inference_grants"
    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    evaluation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    worker_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    assignment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    execution_profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    request_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completion_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    shadow_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    weight_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_assignments.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "shadow_only AND NOT weight_eligible AND request_limit BETWEEN 1 "
            "AND 256 AND prompt_limit BETWEEN 1 AND 2250000 AND "
            "completion_limit BETWEEN 1 AND 250000 AND cost_limit BETWEEN 1 "
            "AND 100000000 AND expires_at > created_at AND (revoked_at IS NULL "
            "OR revoked_at >= created_at)",
            name="hosted_inference_grant_bounds",
        ),
        CheckConstraint(
            "assignment_sha256 ~ '^[0-9a-f]{64}$' AND policy_sha256 ~ "
            "'^[0-9a-f]{64}$' AND execution_profile_sha256 ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(policy)='object' AND "
            "octet_length(policy::text)<=16384",
            name="hosted_inference_grant_authority",
        ),
    )


class CodingHostedInferenceRequest(Base):
    """One irreversible dispatch reservation and optional trusted settlement."""

    __tablename__ = "coding_hosted_inference_requests"
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    locked_request_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_ceiling: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completion_ceiling: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_ceiling: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="reserved")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    finalized_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    prompt_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cost_usd_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    settlement_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_receipt_sha256: Mapped[str | None] = mapped_column(
        Text, nullable=True, unique=True
    )
    settlement: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["grant_id"],
            ["coding_hosted_inference_grants.grant_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("grant_id", "sequence"),
        CheckConstraint(
            "sequence BETWEEN 1 AND 256 AND locked_request_sha256 ~ "
            "'^[0-9a-f]{64}$' AND prompt_ceiling BETWEEN 1 AND 2250000 AND "
            "completion_ceiling BETWEEN 1 AND 250000 AND cost_ceiling BETWEEN "
            "1 AND 100000000",
            name="hosted_inference_request_bounds",
        ),
        CheckConstraint(
            "((state='reserved' AND finalized_at IS NULL) OR "
            "(state='uncertain' AND finalized_at IS NOT NULL AND "
            "finalized_at>=created_at)) AND prompt_tokens IS NULL AND "
            "completion_tokens IS NULL AND cost_usd_micros IS NULL AND "
            "settlement_sha256 IS NULL AND provider_receipt_sha256 IS NULL AND "
            "settlement IS NULL OR (state='settled' AND finalized_at IS NOT "
            "NULL AND finalized_at>=created_at AND prompt_tokens IS NOT NULL "
            "AND prompt_tokens BETWEEN 0 AND prompt_ceiling AND "
            "completion_tokens IS NOT NULL AND completion_tokens BETWEEN 0 AND "
            "completion_ceiling AND cost_usd_micros IS NOT NULL AND "
            "cost_usd_micros BETWEEN 0 AND cost_ceiling AND settlement_sha256 "
            "IS NOT NULL AND settlement_sha256 ~ '^[0-9a-f]{64}$' AND "
            "provider_receipt_sha256 IS NOT NULL AND provider_receipt_sha256 ~ "
            "'^[0-9a-f]{64}$' AND settlement IS NOT NULL AND "
            "jsonb_typeof(settlement)='object' AND "
            "octet_length(settlement::text)<=8192)",
            name="hosted_inference_request_state",
        ),
    )


class CodingHostedGradingClaim(Base):
    __tablename__ = "coding_hosted_grading_claims"
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    claim_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    binding: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_authoring_finalizations.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "jsonb_typeof(binding)='object' AND octet_length(binding::text)<=16384",
            name="hosted_grading_binding",
        ),
    )


class CodingHostedTerminalReservation(Base):
    __tablename__ = "coding_hosted_terminal_reservations"
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    identity: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_grading_claims.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(identity)='object' "
            "AND octet_length(identity::text)<=16384",
            name="hosted_terminal_identity",
        ),
    )


class CodingHostedTerminalFinalization(Base):
    __tablename__ = "coding_hosted_terminal_finalizations"
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    probe_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_terminal_reservations.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "probe_sha256 ~ '^[0-9a-f]{64}$'", name="hosted_terminal_probe"
        ),
    )


class CodingHostedResultDelivery(Base):
    __tablename__ = "coding_hosted_result_deliveries"
    result_sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_terminal_finalizations.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "result_sha256 ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(body)='object' AND octet_length(body::text)<=8192",
            name="hosted_delivery_body",
        ),
    )


class CodingHostedResultAcknowledgement(Base):
    __tablename__ = "coding_hosted_result_acknowledgements"
    result_sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    request_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    acknowledged_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["result_sha256"],
            ["coding_hosted_result_deliveries.result_sha256"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("request_sha256 ~ '^[0-9a-f]{64}$'", name="hosted_ack_request"),
    )


class CodingHostedAuthoringReservation(Base):
    __tablename__ = "coding_hosted_authoring_reservations"
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    identity: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_assignments.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(identity)='object' "
            "AND octet_length(identity::text)<=16384",
            name="hosted_authoring_identity",
        ),
    )


class CodingHostedAuthoringFinalization(Base):
    __tablename__ = "coding_hosted_authoring_finalizations"
    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    probe_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id"],
            ["coding_hosted_authoring_reservations.evaluation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "probe_sha256 ~ '^[0-9a-f]{64}$'", name="hosted_authoring_probe"
        ),
    )


class CodingHostedEvidenceReservation(Base):
    """Append-only native evidence identity; no ciphertext or raw envelope."""

    __tablename__ = "coding_hosted_evidence_reservations"
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    reservation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    identity: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id"],
            ["coding_hosted_inference_requests.request_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' AND "
            "jsonb_typeof(identity)='object' AND octet_length(identity::text)<=16384",
            name="hosted_evidence_identity",
        ),
    )


class CodingHostedEvidenceFinalization(Base):
    """Historical verified readback, never an execution/score result."""

    __tablename__ = "coding_hosted_evidence_finalizations"
    reservation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    probe_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["reservation_id"],
            ["coding_hosted_evidence_reservations.reservation_id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "probe_sha256 ~ '^[0-9a-f]{64}$'", name="hosted_evidence_probe"
        ),
    )


class CodingPrivateV2Release(Base):
    """One immutable, digest-only private Coding v2 release registration."""

    __tablename__ = "coding_private_v2_releases"

    release_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    private_release_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_merkle_root: Mapped[str] = mapped_column(Text, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    transport_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    wrapping_key_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    publication_receipt_sha256: Mapped[str] = mapped_column(
        Text, nullable=False, unique=True
    )
    provider_probe_receipt_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    private_input_authority_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    curator_signing_key_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    publication_source_sha: Mapped[str] = mapped_column(Text, nullable=False)
    publication_object_count: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_registration_sha256: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    registration_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    registration_authority: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    shadow_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    selectable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "release_row_id",
            "registration_sha256",
            name="coding_private_v2_releases_row_registration_key",
        ),
        CheckConstraint(
            "coding_contract_version = 2 AND shadow_only = true "
            "AND selectable = false AND weight_eligible = false "
            "AND publication_object_count BETWEEN 1 AND 10000 "
            "AND previous_registration_sha256 IS NULL",
            name="coding_private_v2_releases_contract_check",
        ),
        CheckConstraint(
            "private_release_sha256 ~ '^[0-9a-f]{64}$' "
            "AND catalog_sha256 ~ '^[0-9a-f]{64}$' "
            "AND catalog_merkle_root ~ '^[0-9a-f]{64}$' "
            "AND payload_sha256 ~ '^[0-9a-f]{64}$' "
            "AND transport_sha256 ~ '^[0-9a-f]{64}$' "
            "AND wrapping_key_sha256 ~ '^[0-9a-f]{64}$' "
            "AND publication_receipt_sha256 ~ '^[0-9a-f]{64}$' "
            "AND provider_probe_receipt_sha256 ~ '^[0-9a-f]{64}$' "
            "AND private_input_authority_sha256 ~ '^[0-9a-f]{64}$' "
            "AND curator_signing_key_sha256 ~ '^[0-9a-f]{64}$' "
            "AND registration_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_private_v2_releases_hashes_check",
        ),
        CheckConstraint(
            "publication_source_sha ~ '^[0-9a-f]{40}$'",
            name="coding_private_v2_releases_source_check",
        ),
        CheckConstraint(
            "octet_length(corpus_release_id) BETWEEN 1 AND 256 "
            "AND corpus_release_id !~ '[[:space:][:cntrl:]]'",
            name="coding_private_v2_releases_identifier_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8 AND length(trim(actor)) BETWEEN 1 AND 120",
            name="coding_private_v2_releases_audit_check",
        ),
        Index("coding_private_v2_releases_created_idx", "created_at"),
    )


class CodingPrivateV2ReleaseEvent(Base):
    """One append-only terminal quarantine or retirement event."""

    __tablename__ = "coding_private_v2_release_events"

    event_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    release_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    expected_registration_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    event_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    shadow_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    selectable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["release_row_id", "expected_registration_sha256"],
            [
                "coding_private_v2_releases.release_row_id",
                "coding_private_v2_releases.registration_sha256",
            ],
            ondelete="RESTRICT",
            name="coding_private_v2_release_events_release_fkey",
        ),
        UniqueConstraint(
            "release_row_id",
            "action",
            name="coding_private_v2_release_events_release_action_key",
        ),
        CheckConstraint(
            "action IN ('quarantined', 'retired') "
            "AND shadow_only = true AND selectable = false "
            "AND weight_eligible = false",
            name="coding_private_v2_release_events_contract_check",
        ),
        CheckConstraint(
            "expected_registration_sha256 ~ '^[0-9a-f]{64}$' "
            "AND event_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_private_v2_release_events_hashes_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8 AND length(trim(actor)) BETWEEN 1 AND 120",
            name="coding_private_v2_release_events_audit_check",
        ),
        Index(
            "coding_private_v2_release_events_release_created_idx",
            "release_row_id",
            "created_at",
        ),
    )


class CodingCatalogExposure(Base):
    """Irreversible private task-version consumption before lease issuance."""

    __tablename__ = "coding_catalog_exposures"

    exposure_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    release_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    manifest_index: Mapped[int] = mapped_column(Integer, nullable=False)
    task_version_id: Mapped[str] = mapped_column(Text, nullable=False)
    task_commitment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    selection_proof_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_membership_proof_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    visible_bundle_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    base_tree_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    memory_bundle_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    environment_image_digest: Mapped[str] = mapped_column(Text, nullable=False)
    resource_profile_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    grader_bundle_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    grader_image_digest: Mapped[str] = mapped_column(Text, nullable=False)
    test_manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    grader_plan_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    exposed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["release_row_id", "corpus_release_id"],
            [
                "coding_catalog_releases.release_row_id",
                "coding_catalog_releases.corpus_release_id",
            ],
            ondelete="RESTRICT",
            name="coding_catalog_exposures_release_fkey",
        ),
        ForeignKeyConstraint(
            ["run_row_id", "corpus_release_id", "run_task_count"],
            [
                "coding_shadow_runs.run_row_id",
                "coding_shadow_runs.corpus_release_id",
                "coding_shadow_runs.task_count",
            ],
            ondelete="RESTRICT",
            name="coding_catalog_exposures_run_fkey",
        ),
        UniqueConstraint(
            "task_version_id",
            name="coding_catalog_exposures_task_version_key",
        ),
        UniqueConstraint(
            "run_row_id",
            "manifest_index",
            name="coding_catalog_exposures_run_index_key",
        ),
        CheckConstraint(
            "run_task_count BETWEEN 1 AND 100 "
            "AND manifest_index >= 0 AND manifest_index < run_task_count",
            name="coding_catalog_exposures_index_check",
        ),
        CheckConstraint(
            "octet_length(task_version_id) BETWEEN 1 AND 256 "
            "AND task_version_id !~ '[[:space:][:cntrl:]]'",
            name="coding_catalog_exposures_task_version_check",
        ),
        CheckConstraint(
            "task_commitment_sha256 ~ '^[0-9a-f]{64}$' "
            "AND selection_proof_sha256 ~ '^[0-9a-f]{64}$' "
            "AND catalog_membership_proof_sha256 ~ '^[0-9a-f]{64}$' "
            "AND visible_bundle_sha256 ~ '^[0-9a-f]{64}$' "
            "AND base_tree_sha256 ~ '^[0-9a-f]{64}$' "
            "AND memory_bundle_sha256 ~ '^[0-9a-f]{64}$' "
            "AND resource_profile_sha256 ~ '^[0-9a-f]{64}$' "
            "AND grader_bundle_sha256 ~ '^[0-9a-f]{64}$' "
            "AND test_manifest_sha256 ~ '^[0-9a-f]{64}$' "
            "AND grader_plan_sha256 ~ '^[0-9a-f]{64}$' "
            "AND environment_image_digest ~ '^sha256:[0-9a-f]{64}$' "
            "AND grader_image_digest ~ '^sha256:[0-9a-f]{64}$'",
            name="coding_catalog_exposures_digests_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_catalog_exposures_weight_ineligible",
        ),
        Index("coding_catalog_exposures_run_idx", "run_row_id", "manifest_index"),
    )


class CodingSelectionAssignmentRow(Base):
    """One immutable future-height assignment created before task selection."""

    __tablename__ = "coding_selection_assignments"

    assignment_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    assignment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    release_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_run_id: Mapped[str] = mapped_column(Text, nullable=False)
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_commitment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    anchor_block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    anchor_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    selection_delay_blocks: Mapped[int] = mapped_column(Integer, nullable=False)
    selection_block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    core_qualification_observation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    certification_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    assignment: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="coding_selection_assignments_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["release_row_id", "corpus_release_id"],
            [
                "coding_catalog_releases.release_row_id",
                "coding_catalog_releases.corpus_release_id",
            ],
            ondelete="RESTRICT",
            name="coding_selection_assignments_release_fkey",
        ),
        ForeignKeyConstraint(
            ["release_row_id", "catalog_commitment_sha256"],
            [
                "coding_catalog_releases.release_row_id",
                "coding_catalog_releases.commitment_sha256",
            ],
            ondelete="RESTRICT",
            name="coding_selection_assignments_commitment_fkey",
        ),
        ForeignKeyConstraint(
            ["core_qualification_observation_id"],
            ["core_qualification_observations.observation_id"],
            ondelete="RESTRICT",
            name="coding_selection_assignments_core_observation_fkey",
        ),
        ForeignKeyConstraint(
            ["certification_row_id"],
            ["coding_capability_certifications.certification_row_id"],
            ondelete="RESTRICT",
            name="coding_selection_assignments_certification_fkey",
        ),
        UniqueConstraint(
            "assignment_sha256",
            name="coding_selection_assignments_assignment_sha256_key",
        ),
        UniqueConstraint(
            "agent_id",
            "coding_contract_version",
            "coding_run_id",
            name="coding_selection_assignments_identity_key",
        ),
        UniqueConstraint(
            "agent_id",
            "artifact_sha256",
            "screened_image_sha256",
            "coding_contract_version",
            name="coding_selection_assignments_artifact_key",
        ),
        UniqueConstraint(
            "assignment_row_id",
            "assignment_sha256",
            "agent_id",
            "artifact_sha256",
            "screened_image_sha256",
            "bench_version",
            "coding_contract_version",
            "coding_run_id",
            "corpus_release_id",
            "selection_block_number",
            "task_count",
            name="coding_selection_assignments_run_authority_key",
        ),
        CheckConstraint(
            "assignment_sha256 ~ '^[0-9a-f]{64}$' "
            "AND artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND catalog_commitment_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_selection_assignments_hashes_check",
        ),
        CheckConstraint(
            "anchor_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="coding_selection_assignments_anchor_hash_check",
        ),
        CheckConstraint(
            "bench_version >= 7 AND coding_contract_version = 1 "
            "AND anchor_block_number > 0 "
            "AND selection_delay_blocks BETWEEN 1 AND 10000 "
            "AND selection_block_number = anchor_block_number + selection_delay_blocks "
            "AND task_count = 1 AND weight_eligible = false",
            name="coding_selection_assignments_contract_check",
        ),
        CheckConstraint(
            "octet_length(coding_run_id) BETWEEN 1 AND 256 "
            "AND octet_length(corpus_release_id) BETWEEN 1 AND 256 "
            "AND coding_run_id !~ '[[:space:][:cntrl:]]' "
            "AND corpus_release_id !~ '[[:space:][:cntrl:]]'",
            name="coding_selection_assignments_identifiers_check",
        ),
        CheckConstraint(
            "assigned_at = created_at",
            name="coding_selection_assignments_time_check",
        ),
        Index(
            "coding_selection_assignments_agent_created_idx",
            "agent_id",
            "created_at",
        ),
        Index(
            "coding_selection_assignments_height_idx",
            "selection_block_number",
            "created_at",
        ),
    )


class CodingShadowRun(Base):
    """One immutable shared run authority for the shadow coding pipeline."""

    __tablename__ = "coding_shadow_runs"

    run_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_run_id: Mapped[str] = mapped_column(Text, nullable=False)
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False)
    catalog_merkle_root: Mapped[str] = mapped_column(Text, nullable=False)
    selection_derivation_id: Mapped[str] = mapped_column(Text, nullable=False)
    selection_chain_genesis_hash: Mapped[str] = mapped_column(Text, nullable=False)
    selection_block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    selection_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    grader_contract_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    task_set_id: Mapped[str] = mapped_column(Text, nullable=False)
    task_set_manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    run_manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    core_qualification_observation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="coding_shadow_runs_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["core_qualification_observation_id"],
            ["core_qualification_observations.observation_id"],
            ondelete="CASCADE",
            name="coding_shadow_runs_core_observation_fkey",
        ),
        UniqueConstraint(
            "agent_id",
            "coding_contract_version",
            "coding_run_id",
            name="coding_shadow_runs_identity_key",
        ),
        UniqueConstraint(
            "run_row_id",
            "task_count",
            name="coding_shadow_runs_run_task_count_key",
        ),
        UniqueConstraint(
            "run_row_id",
            "corpus_release_id",
            "task_count",
            name="coding_shadow_runs_run_corpus_task_count_key",
        ),
        UniqueConstraint(
            "run_row_id",
            "agent_id",
            "artifact_sha256",
            "screened_image_sha256",
            "bench_version",
            "coding_contract_version",
            "coding_run_id",
            "corpus_release_id",
            "selection_block_number",
            "selection_block_hash",
            "task_count",
            name="coding_shadow_runs_issuance_authority_key",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND catalog_merkle_root ~ '^[0-9a-f]{64}$' "
            "AND inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND grader_contract_sha256 ~ '^[0-9a-f]{64}$' "
            "AND task_set_manifest_sha256 ~ '^[0-9a-f]{64}$' "
            "AND run_manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_shadow_runs_hashes_check",
        ),
        CheckConstraint(
            "selection_chain_genesis_hash ~ '^0x[0-9a-f]{64}$' "
            "AND selection_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="coding_shadow_runs_block_hashes_check",
        ),
        CheckConstraint(
            "bench_version >= 7 AND coding_contract_version = 1 "
            "AND selection_block_number > 0 AND task_count BETWEEN 1 AND 100",
            name="coding_shadow_runs_bounds_check",
        ),
        CheckConstraint(
            "octet_length(coding_run_id) BETWEEN 1 AND 256 "
            "AND octet_length(corpus_release_id) BETWEEN 1 AND 256 "
            "AND octet_length(selection_derivation_id) BETWEEN 1 AND 128 "
            "AND octet_length(task_set_id) BETWEEN 1 AND 256 "
            "AND coding_run_id !~ '[[:space:][:cntrl:]]' "
            "AND corpus_release_id !~ '[[:space:][:cntrl:]]' "
            "AND selection_derivation_id !~ '[[:space:][:cntrl:]]' "
            "AND task_set_id !~ '[[:space:][:cntrl:]]'",
            name="coding_shadow_runs_identifiers_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_shadow_runs_weight_ineligible",
        ),
        Index(
            "coding_shadow_runs_agent_created_idx",
            "agent_id",
            "created_at",
        ),
    )


class CodingShadowRunIssuance(Base):
    """One immutable finalized assignment-to-run issuance bridge."""

    __tablename__ = "coding_shadow_run_issuances"

    assignment_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    assignment_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    coding_run_id: Mapped[str] = mapped_column(Text, nullable=False)
    corpus_release_id: Mapped[str] = mapped_column(Text, nullable=False)
    selection_block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    selection_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    selection_candidate_probe: Mapped[int] = mapped_column(Integer, nullable=False)
    selection_catalog_index: Mapped[int] = mapped_column(Integer, nullable=False)
    selection_proof_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    selection_block_timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        UniqueConstraint(
            "run_row_id",
            name="coding_shadow_run_issuances_run_key",
        ),
        ForeignKeyConstraint(
            [
                "assignment_row_id",
                "assignment_sha256",
                "agent_id",
                "artifact_sha256",
                "screened_image_sha256",
                "bench_version",
                "coding_contract_version",
                "coding_run_id",
                "corpus_release_id",
                "selection_block_number",
                "task_count",
            ],
            [
                "coding_selection_assignments.assignment_row_id",
                "coding_selection_assignments.assignment_sha256",
                "coding_selection_assignments.agent_id",
                "coding_selection_assignments.artifact_sha256",
                "coding_selection_assignments.screened_image_sha256",
                "coding_selection_assignments.bench_version",
                "coding_selection_assignments.coding_contract_version",
                "coding_selection_assignments.coding_run_id",
                "coding_selection_assignments.corpus_release_id",
                "coding_selection_assignments.selection_block_number",
                "coding_selection_assignments.task_count",
            ],
            ondelete="RESTRICT",
            name="coding_shadow_run_issuances_assignment_fkey",
        ),
        ForeignKeyConstraint(
            [
                "run_row_id",
                "agent_id",
                "artifact_sha256",
                "screened_image_sha256",
                "bench_version",
                "coding_contract_version",
                "coding_run_id",
                "corpus_release_id",
                "selection_block_number",
                "selection_block_hash",
                "task_count",
            ],
            [
                "coding_shadow_runs.run_row_id",
                "coding_shadow_runs.agent_id",
                "coding_shadow_runs.artifact_sha256",
                "coding_shadow_runs.screened_image_sha256",
                "coding_shadow_runs.bench_version",
                "coding_shadow_runs.coding_contract_version",
                "coding_shadow_runs.coding_run_id",
                "coding_shadow_runs.corpus_release_id",
                "coding_shadow_runs.selection_block_number",
                "coding_shadow_runs.selection_block_hash",
                "coding_shadow_runs.task_count",
            ],
            ondelete="RESTRICT",
            name="coding_shadow_run_issuances_run_fkey",
        ),
        CheckConstraint(
            "assignment_sha256 ~ '^[0-9a-f]{64}$' "
            "AND artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND screened_image_sha256 ~ '^[0-9a-f]{64}$' "
            "AND selection_proof_sha256 ~ '^[0-9a-f]{64}$'",
            name="coding_shadow_run_issuances_hashes_check",
        ),
        CheckConstraint(
            "selection_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="coding_shadow_run_issuances_block_hash_check",
        ),
        CheckConstraint(
            "bench_version >= 7 AND coding_contract_version = 1 "
            "AND selection_block_number > 0 AND task_count = 1 "
            "AND selection_candidate_probe BETWEEN 0 AND 999999 "
            "AND selection_catalog_index BETWEEN 0 AND 999999 "
            "AND weight_eligible = false "
            "AND issued_at >= selection_block_timestamp - interval '5 seconds'",
            name="coding_shadow_run_issuances_contract_check",
        ),
        CheckConstraint(
            "octet_length(coding_run_id) BETWEEN 1 AND 256 "
            "AND octet_length(corpus_release_id) BETWEEN 1 AND 256 "
            "AND coding_run_id !~ '[[:space:][:cntrl:]]' "
            "AND corpus_release_id !~ '[[:space:][:cntrl:]]'",
            name="coding_shadow_run_issuances_identifiers_check",
        ),
        Index(
            "coding_shadow_run_issuances_agent_issued_idx",
            "agent_id",
            "issued_at",
        ),
    )


class CodingShadowTicket(Base):
    """Validator-specific lease over one immutable shared coding run."""

    __tablename__ = "coding_shadow_tickets"

    ticket_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    certification_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    claim_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    claim_instance_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim_acquired_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    claim_heartbeat_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    claim_started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["run_row_id", "task_count"],
            ["coding_shadow_runs.run_row_id", "coding_shadow_runs.task_count"],
            ondelete="CASCADE",
            name="coding_shadow_tickets_run_fkey",
        ),
        ForeignKeyConstraint(
            ["certification_row_id"],
            ["coding_capability_certifications.certification_row_id"],
            ondelete="CASCADE",
            name="coding_shadow_tickets_certification_fkey",
        ),
        UniqueConstraint(
            "run_row_id",
            "validator_hotkey",
            name="coding_shadow_tickets_run_validator_key",
        ),
        UniqueConstraint(
            "ticket_id",
            "run_row_id",
            "task_count",
            name="coding_shadow_tickets_ticket_run_task_count_key",
        ),
        CheckConstraint(
            "task_count BETWEEN 1 AND 100",
            name="coding_shadow_tickets_task_count_check",
        ),
        CheckConstraint(
            "validator_hotkey ~ '^[1-9A-HJ-NP-Za-km-z]{47,48}$'",
            name="coding_shadow_tickets_validator_check",
        ),
        CheckConstraint(
            "deadline > issued_at AND deadline <= issued_at + interval '2 hours'",
            name="coding_shadow_tickets_deadline_check",
        ),
        CheckConstraint(
            "(claim_generation = 0 AND claim_instance_id IS NULL "
            "AND claim_acquired_at IS NULL AND claim_heartbeat_at IS NULL "
            "AND claim_expires_at IS NULL AND claim_started_at IS NULL) OR "
            "(claim_generation BETWEEN 1 AND 2147483647 AND "
            "((claim_instance_id IS NULL AND claim_acquired_at IS NULL "
            "AND claim_heartbeat_at IS NULL AND claim_expires_at IS NULL "
            "AND claim_started_at IS NULL) OR "
            "(claim_instance_id IS NOT NULL AND "
            "octet_length(claim_instance_id) BETWEEN 1 AND 128 "
            "AND claim_instance_id !~ '[[:space:][:cntrl:]]' "
            "AND claim_acquired_at IS NOT NULL AND claim_heartbeat_at IS NOT NULL "
            "AND claim_expires_at IS NOT NULL "
            "AND claim_heartbeat_at >= claim_acquired_at "
            "AND claim_expires_at > claim_heartbeat_at "
            "AND claim_expires_at <= deadline "
            "AND (claim_started_at IS NULL OR "
            "(claim_started_at >= claim_acquired_at "
            "AND claim_started_at <= claim_heartbeat_at "
            "AND claim_started_at < deadline)))))",
            name="coding_shadow_tickets_claim_check",
        ),
        Index(
            "coding_shadow_tickets_validator_deadline_idx",
            "validator_hotkey",
            "deadline",
        ),
        Index(
            "coding_shadow_tickets_claim_instance_idx",
            "validator_hotkey",
            "claim_instance_id",
            "claim_expires_at",
        ),
        Index(
            "coding_shadow_tickets_claim_instance_key",
            "validator_hotkey",
            "claim_instance_id",
            unique=True,
            postgresql_where=text("claim_instance_id IS NOT NULL"),
        ),
    )


class CodingSealedEvidenceReservation(Base):
    """Append-only exact-byte authority committed before provider contact."""

    __tablename__ = "coding_sealed_evidence_reservations"

    reservation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    claim_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    instance_id: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    evidence_kind: Mapped[str] = mapped_column(Text, nullable=False)
    plaintext_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    plaintext_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ciphertext_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    ciphertext_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    object_key_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    envelope_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    wrapping_key_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    aad_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id"],
            ["coding_shadow_tickets.ticket_id"],
            ondelete="CASCADE",
            name="coding_sealed_evidence_reservations_ticket_fkey",
        ),
        UniqueConstraint(
            "ticket_id",
            "claim_generation",
            "evidence_kind",
            name="coding_sealed_evidence_reservations_ticket_generation_kind_key",
        ),
        UniqueConstraint(
            "reservation_id",
            "identity_sha256",
            name="coding_sealed_evidence_reservations_identity_key",
        ),
        UniqueConstraint(
            "identity_sha256",
            name="coding_sealed_evidence_reservations_identity_sha_key",
        ),
        CheckConstraint(
            "claim_generation BETWEEN 1 AND 2147483647 "
            "AND validator_hotkey ~ '^[1-9A-HJ-NP-Za-km-z]{47,48}$' "
            "AND octet_length(instance_id) BETWEEN 1 AND 128 "
            "AND instance_id !~ '[[:space:][:cntrl:]]' "
            "AND plaintext_sha256 ~ '^[0-9a-f]{64}$' "
            "AND ciphertext_sha256 ~ '^[0-9a-f]{64}$' "
            "AND object_key_sha256 ~ '^[0-9a-f]{64}$' "
            "AND envelope_sha256 ~ '^[0-9a-f]{64}$' "
            "AND wrapping_key_sha256 ~ '^[0-9a-f]{64}$' "
            "AND aad_sha256 ~ '^[0-9a-f]{64}$' "
            "AND identity_sha256 ~ '^[0-9a-f]{64}$' "
            "AND ciphertext_size_bytes = plaintext_size_bytes + 16 "
            "AND weight_eligible = false",
            name="coding_sealed_evidence_reservations_authority_check",
        ),
        CheckConstraint(
            "(evidence_kind = 'authoring-transcript' "
            "AND plaintext_size_bytes BETWEEN 1 AND 536870912) OR "
            "(evidence_kind = 'frozen-submission' "
            "AND plaintext_size_bytes BETWEEN 1 AND 134217728) OR "
            "(evidence_kind IN ('authoring-publication-request', "
            "'terminal-publication-request') "
            "AND plaintext_size_bytes BETWEEN 1 AND 4194304) OR "
            "(evidence_kind IN ('authoring-publication-acknowledgement', "
            "'terminal-publication-acknowledgement') "
            "AND plaintext_size_bytes BETWEEN 1 AND 1048576)",
            name="coding_sealed_evidence_reservations_kind_size_check",
        ),
        Index(
            "coding_sealed_evidence_reservations_ticket_created_idx",
            "ticket_id",
            "created_at",
        ),
    )


class CodingSealedEvidenceFinalization(Base):
    """Append-only full-byte verification of one exact reservation."""

    __tablename__ = "coding_sealed_evidence_finalizations"

    reservation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    identity_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    storage_status: Mapped[str] = mapped_column(Text, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    finalized_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["reservation_id", "identity_sha256"],
            [
                "coding_sealed_evidence_reservations.reservation_id",
                "coding_sealed_evidence_reservations.identity_sha256",
            ],
            ondelete="CASCADE",
            name="coding_sealed_evidence_finalizations_reservation_fkey",
        ),
        CheckConstraint(
            "identity_sha256 ~ '^[0-9a-f]{64}$' "
            "AND storage_status IN ('uploaded', 'reused') "
            "AND weight_eligible = false",
            name="coding_sealed_evidence_finalizations_authority_check",
        ),
        Index(
            "coding_sealed_evidence_finalizations_finalized_idx",
            "finalized_at",
        ),
    )


class CodingInferenceGrant(Base):
    """One locked Luna capability bound to one shadow coding ticket."""

    __tablename__ = "coding_inference_grants"

    grant_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    case_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile_capability_id: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider_api: Mapped[str] = mapped_column(Text, nullable=False)
    provider_route: Mapped[str] = mapped_column(Text, nullable=False)
    receipt_provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_route_profile: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_guardrail: Mapped[str] = mapped_column(Text, nullable=False)
    provider_pipeline_policy: Mapped[str] = mapped_column(Text, nullable=False)
    provider_cache_policy: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning_effort: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    bearer_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    revoke_bearer_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    broker_public_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completion_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_budget_usd_micros: Mapped[int] = mapped_column(BigInteger, nullable=False)
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    cost_usd_micros: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "run_row_id", "task_count"],
            [
                "coding_shadow_tickets.ticket_id",
                "coding_shadow_tickets.run_row_id",
                "coding_shadow_tickets.task_count",
            ],
            ondelete="CASCADE",
            name="coding_inference_grants_ticket_fkey",
        ),
        UniqueConstraint(
            "ticket_id",
            name="coding_inference_grants_ticket_key",
        ),
        UniqueConstraint(
            "grant_id",
            "ticket_id",
            name="coding_inference_grants_grant_ticket_key",
        ),
        CheckConstraint(
            "task_count = 1 AND generation BETWEEN 0 AND 2147483647 "
            "AND request_budget BETWEEN 1 AND 256 "
            "AND prompt_token_budget BETWEEN 1 AND 2000000 "
            "AND completion_token_budget BETWEEN 1 AND 250000 "
            "AND cost_budget_usd_micros BETWEEN 1 AND 100000000",
            name="coding_inference_grants_authority_bounds_check",
        ),
        CheckConstraint(
            "request_count BETWEEN 0 AND request_budget "
            "AND prompt_tokens >= 0 "
            "AND completion_tokens >= 0 "
            "AND cost_usd_micros >= 0 "
            "AND active_requests BETWEEN 0 AND 1",
            name="coding_inference_grants_accounting_check",
        ),
        CheckConstraint(
            "inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (bearer_digest IS NULL OR bearer_digest ~ '^[0-9a-f]{64}$') "
            "AND (revoke_bearer_digest IS NULL OR "
            "revoke_bearer_digest ~ '^[0-9a-f]{64}$') "
            "AND (broker_public_key IS NULL OR "
            "broker_public_key ~ '^[A-Za-z0-9_-]{43}$')",
            name="coding_inference_grants_crypto_check",
        ),
        CheckConstraint(
            "model = 'openai/gpt-5.6-luna' "
            "AND provider_api = 'openrouter' "
            "AND provider_account_guardrail = 'openrouter_private_account_v1' "
            "AND provider_pipeline_policy = 'no_plugins_no_transforms_v1' "
            "AND provider_cache_policy = 'disabled_v1' "
            "AND reasoning_effort = 'medium'",
            name="coding_inference_grants_locked_route_check",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'revoked', 'exhausted') "
            "AND ((status = 'pending' AND generation = 0 "
            "AND bearer_digest IS NULL AND revoke_bearer_digest IS NULL "
            "AND broker_public_key IS NULL) "
            "OR (status = 'active' AND generation > 0 "
            "AND bearer_digest IS NOT NULL AND broker_public_key IS NOT NULL) "
            "OR (status IN ('revoked', 'exhausted') "
            "AND bearer_digest IS NULL AND broker_public_key IS NULL)) "
            "AND ((status = 'revoked') = (revoked_at IS NOT NULL))",
            name="coding_inference_grants_state_check",
        ),
        CheckConstraint(
            "octet_length(case_id) BETWEEN 1 AND 256 "
            "AND octet_length(profile_capability_id) BETWEEN 1 AND 256 "
            "AND octet_length(provider_route) BETWEEN 1 AND 128 "
            "AND octet_length(receipt_provider) BETWEEN 1 AND 128 "
            "AND octet_length(provider_route_profile) BETWEEN 1 AND 128 "
            "AND case_id !~ '[[:space:][:cntrl:]]' "
            "AND profile_capability_id !~ '[[:space:][:cntrl:]]'",
            name="coding_inference_grants_identifiers_check",
        ),
        CheckConstraint(
            "expires_at > created_at AND weight_eligible = false",
            name="coding_inference_grants_shadow_check",
        ),
        Index(
            "coding_inference_grants_validator_expiry_idx",
            "validator_hotkey",
            "expires_at",
            postgresql_where=text("status IN ('pending', 'active')"),
        ),
    )


class CodingCertificationInferenceGrant(Base):
    """One locked Luna capability bound to one claimed certification lease."""

    __tablename__ = "coding_certification_inference_grants"

    grant_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    lease_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    case_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile_capability_id: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider_api: Mapped[str] = mapped_column(Text, nullable=False)
    provider_route: Mapped[str] = mapped_column(Text, nullable=False)
    receipt_provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_route_profile: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_guardrail: Mapped[str] = mapped_column(Text, nullable=False)
    provider_pipeline_policy: Mapped[str] = mapped_column(Text, nullable=False)
    provider_cache_policy: Mapped[str] = mapped_column(Text, nullable=False)
    reasoning_effort: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    bearer_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    revoke_bearer_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    broker_public_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completion_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_budget_usd_micros: Mapped[int] = mapped_column(BigInteger, nullable=False)
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    cost_usd_micros: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["lease_id"],
            ["coding_certification_leases.lease_id"],
            ondelete="CASCADE",
            name="coding_certification_inference_grants_lease_fkey",
        ),
        UniqueConstraint(
            "lease_id",
            name="coding_certification_inference_grants_lease_key",
        ),
        UniqueConstraint(
            "grant_id",
            "lease_id",
            name="coding_certification_inference_grants_grant_lease_key",
        ),
        CheckConstraint(
            "generation BETWEEN 0 AND 2147483647 "
            "AND request_budget BETWEEN 1 AND 256 "
            "AND prompt_token_budget BETWEEN 1 AND 2000000 "
            "AND completion_token_budget BETWEEN 1 AND 250000 "
            "AND cost_budget_usd_micros BETWEEN 1 AND 100000000",
            name="coding_certification_inference_grants_bounds_check",
        ),
        CheckConstraint(
            "request_count BETWEEN 0 AND request_budget "
            "AND prompt_tokens >= 0 AND completion_tokens >= 0 "
            "AND cost_usd_micros >= 0 AND active_requests BETWEEN 0 AND 1",
            name="coding_certification_inference_grants_accounting_check",
        ),
        CheckConstraint(
            "inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (bearer_digest IS NULL OR bearer_digest ~ '^[0-9a-f]{64}$') "
            "AND (revoke_bearer_digest IS NULL OR "
            "revoke_bearer_digest ~ '^[0-9a-f]{64}$') "
            "AND (broker_public_key IS NULL OR "
            "broker_public_key ~ '^[A-Za-z0-9_-]{43}$')",
            name="coding_certification_inference_grants_crypto_check",
        ),
        CheckConstraint(
            "model = 'openai/gpt-5.6-luna' "
            "AND provider_api = 'openrouter' "
            "AND provider_account_guardrail = 'openrouter_private_account_v1' "
            "AND provider_pipeline_policy = 'no_plugins_no_transforms_v1' "
            "AND provider_cache_policy = 'disabled_v1' "
            "AND reasoning_effort = 'medium'",
            name="coding_certification_inference_grants_route_check",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'revoked', 'exhausted') "
            "AND ((status = 'pending' AND generation = 0 "
            "AND bearer_digest IS NULL AND revoke_bearer_digest IS NULL "
            "AND broker_public_key IS NULL) "
            "OR (status = 'active' AND generation > 0 "
            "AND bearer_digest IS NOT NULL AND broker_public_key IS NOT NULL) "
            "OR (status IN ('revoked', 'exhausted') "
            "AND bearer_digest IS NULL AND broker_public_key IS NULL)) "
            "AND ((status = 'revoked') = (revoked_at IS NOT NULL))",
            name="coding_certification_inference_grants_state_check",
        ),
        CheckConstraint(
            "octet_length(case_id) BETWEEN 1 AND 256 "
            "AND octet_length(profile_capability_id) BETWEEN 1 AND 256 "
            "AND case_id !~ '[[:space:][:cntrl:]]' "
            "AND profile_capability_id !~ '[[:space:][:cntrl:]]' "
            "AND expires_at > created_at AND weight_eligible = false",
            name="coding_certification_inference_grants_shadow_check",
        ),
        Index(
            "coding_certification_inference_grants_validator_expiry_idx",
            "validator_hotkey",
            "expires_at",
            postgresql_where=text("status IN ('pending', 'active')"),
        ),
    )


class CodingCertificationInferenceRequest(Base):
    """One durable canary request reservation and its trusted settlement."""

    __tablename__ = "coding_certification_inference_requests"

    request_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    lease_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    request_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    case_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile_capability_id: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    locked_request_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    provider_settlement_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_generation_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_settlement_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    unsettled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["grant_id", "lease_id"],
            [
                "coding_certification_inference_grants.grant_id",
                "coding_certification_inference_grants.lease_id",
            ],
            ondelete="CASCADE",
            name="coding_certification_inference_requests_grant_fkey",
        ),
        UniqueConstraint(
            "grant_id",
            "sequence",
            name="coding_certification_inference_requests_grant_sequence_key",
        ),
        UniqueConstraint(
            "grant_id",
            "request_sequence",
            "attempt",
            name="coding_certification_inference_requests_request_attempt_key",
        ),
        UniqueConstraint(
            "grant_id",
            "request_id",
            "attempt",
            name="coding_certification_inference_requests_request_id_attempt_key",
        ),
        UniqueConstraint(
            "provider_settlement_sha256",
            name="coding_certification_inference_requests_settlement_key",
        ),
        UniqueConstraint(
            "provider_generation_id",
            name="coding_certification_inference_requests_provider_generation_key",
        ),
        CheckConstraint(
            "generation BETWEEN 1 AND 2147483647 "
            "AND sequence BETWEEN 1 AND 1100 "
            "AND request_sequence BETWEEN 1 AND 256 "
            "AND attempt BETWEEN 1 AND 3",
            name="coding_certification_inference_requests_order_check",
        ),
        CheckConstraint(
            "inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND locked_request_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (provider_settlement_sha256 IS NULL OR "
            "provider_settlement_sha256 ~ '^[0-9a-f]{64}$') "
            "AND (provider_generation_id IS NULL OR "
            "(octet_length(provider_generation_id) BETWEEN 1 AND 256 "
            "AND provider_generation_id !~ '[[:space:][:cntrl:]]'))",
            name="coding_certification_inference_requests_digests_check",
        ),
        CheckConstraint(
            "octet_length(case_id) BETWEEN 1 AND 256 "
            "AND octet_length(profile_capability_id) BETWEEN 1 AND 256 "
            "AND case_id !~ '[[:space:][:cntrl:]]' "
            "AND profile_capability_id !~ '[[:space:][:cntrl:]]' "
            "AND (provider_settlement_json IS NULL OR "
            "octet_length(provider_settlement_json) BETWEEN 1 AND 65536)",
            name="coding_certification_inference_requests_bounds_check",
        ),
        CheckConstraint(
            "status IN ('started', 'receipt_free_retry', 'complete', "
            "'provider_failure', 'unsettled') "
            "AND ((status = 'started' "
            "AND provider_settlement_sha256 IS NULL "
            "AND provider_generation_id IS NULL "
            "AND provider_settlement_json IS NULL "
            "AND unsettled_reason IS NULL AND settled_at IS NULL) "
            "OR (status IN ('receipt_free_retry', 'complete', "
            "'provider_failure') "
            "AND provider_settlement_sha256 IS NOT NULL "
            "AND provider_settlement_json IS NOT NULL "
            "AND unsettled_reason IS NULL AND settled_at IS NOT NULL) "
            "OR (status = 'unsettled' "
            "AND provider_settlement_sha256 IS NULL "
            "AND provider_generation_id IS NULL "
            "AND provider_settlement_json IS NULL "
            "AND unsettled_reason IN ('provider_settlement_unavailable', "
            "'provider_response_lost', 'relay_infrastructure', "
            "'invalid_provider_settlement') "
            "AND settled_at IS NOT NULL)) "
            "AND (settled_at IS NULL OR settled_at >= started_at) "
            "AND weight_eligible = false",
            name="coding_certification_inference_requests_state_check",
        ),
        Index(
            "coding_certification_inference_requests_grant_status_idx",
            "grant_id",
            "status",
            "sequence",
        ),
    )


class CodingInferenceRequest(Base):
    """One durable request reservation and its trusted provider settlement."""

    __tablename__ = "coding_inference_requests"

    request_row_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    request_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    case_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile_capability_id: Mapped[str] = mapped_column(Text, nullable=False)
    inference_grant_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    locked_request_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    provider_settlement_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_generation_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_settlement_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    unsettled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["grant_id", "ticket_id"],
            [
                "coding_inference_grants.grant_id",
                "coding_inference_grants.ticket_id",
            ],
            ondelete="CASCADE",
            name="coding_inference_requests_grant_fkey",
        ),
        UniqueConstraint(
            "grant_id",
            "sequence",
            name="coding_inference_requests_grant_sequence_key",
        ),
        UniqueConstraint(
            "grant_id",
            "request_sequence",
            "attempt",
            name="coding_inference_requests_request_attempt_key",
        ),
        UniqueConstraint(
            "grant_id",
            "request_id",
            "attempt",
            name="coding_inference_requests_request_id_attempt_key",
        ),
        UniqueConstraint(
            "provider_settlement_sha256",
            name="coding_inference_requests_settlement_key",
        ),
        UniqueConstraint(
            "provider_generation_id",
            name="coding_inference_requests_provider_generation_key",
        ),
        CheckConstraint(
            "generation BETWEEN 1 AND 2147483647 "
            "AND sequence BETWEEN 1 AND 1100 "
            "AND request_sequence BETWEEN 1 AND 256 "
            "AND attempt BETWEEN 1 AND 3",
            name="coding_inference_requests_order_check",
        ),
        CheckConstraint(
            "inference_grant_sha256 ~ '^[0-9a-f]{64}$' "
            "AND locked_request_sha256 ~ '^[0-9a-f]{64}$' "
            "AND (provider_settlement_sha256 IS NULL OR "
            "provider_settlement_sha256 ~ '^[0-9a-f]{64}$') "
            "AND (provider_generation_id IS NULL OR "
            "(octet_length(provider_generation_id) BETWEEN 1 AND 256 "
            "AND provider_generation_id !~ '[[:space:][:cntrl:]]'))",
            name="coding_inference_requests_digests_check",
        ),
        CheckConstraint(
            "octet_length(case_id) BETWEEN 1 AND 256 "
            "AND octet_length(profile_capability_id) BETWEEN 1 AND 256 "
            "AND case_id !~ '[[:space:][:cntrl:]]' "
            "AND profile_capability_id !~ '[[:space:][:cntrl:]]' "
            "AND (provider_settlement_json IS NULL OR "
            "octet_length(provider_settlement_json) BETWEEN 1 AND 65536)",
            name="coding_inference_requests_bounds_check",
        ),
        CheckConstraint(
            "status IN ('started', 'receipt_free_retry', 'complete', "
            "'provider_failure', 'unsettled') "
            "AND ((status = 'started' "
            "AND provider_settlement_sha256 IS NULL "
            "AND provider_generation_id IS NULL "
            "AND provider_settlement_json IS NULL "
            "AND unsettled_reason IS NULL AND settled_at IS NULL) "
            "OR (status IN ('receipt_free_retry', 'complete', "
            "'provider_failure') "
            "AND provider_settlement_sha256 IS NOT NULL "
            "AND provider_settlement_json IS NOT NULL "
            "AND unsettled_reason IS NULL AND settled_at IS NOT NULL) "
            "OR (status = 'unsettled' "
            "AND provider_settlement_sha256 IS NULL "
            "AND provider_generation_id IS NULL "
            "AND provider_settlement_json IS NULL "
            "AND unsettled_reason IN ('provider_settlement_unavailable', "
            "'provider_response_lost', 'relay_infrastructure', "
            "'invalid_provider_settlement') "
            "AND settled_at IS NOT NULL)) "
            "AND (settled_at IS NULL OR settled_at >= started_at) "
            "AND weight_eligible = false",
            name="coding_inference_requests_state_check",
        ),
        Index(
            "coding_inference_requests_grant_status_idx",
            "grant_id",
            "status",
            "sequence",
        ),
    )


class CodingShadowAuthoringFreeze(Base):
    """One immutable validator-signed freeze transition for a shadow ticket."""

    __tablename__ = "coding_shadow_authoring_freezes"

    freeze_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    authoring_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    authoring_event_root: Mapped[str] = mapped_column(Text, nullable=False)
    authoring_transcript_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    authoring_transcript_object_key: Mapped[str] = mapped_column(Text, nullable=False)
    authoring_transcript_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    authoring_event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_patch_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    frozen_submission_object_key: Mapped[str] = mapped_column(Text, nullable=False)
    changed_path_root: Mapped[str] = mapped_column(Text, nullable=False)
    final_tree_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    changed_path_count: Mapped[int] = mapped_column(Integer, nullable=False)
    changed_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    protected_paths_intact: Mapped[bool] = mapped_column(Boolean, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "run_row_id", "task_count"],
            [
                "coding_shadow_tickets.ticket_id",
                "coding_shadow_tickets.run_row_id",
                "coding_shadow_tickets.task_count",
            ],
            ondelete="CASCADE",
            name="coding_shadow_authoring_freezes_ticket_fkey",
        ),
        UniqueConstraint(
            "ticket_id",
            name="coding_shadow_authoring_freezes_ticket_key",
        ),
        CheckConstraint(
            "authoring_evidence_sha256 ~ '^[0-9a-f]{64}$' "
            "AND authoring_event_root ~ '^[0-9a-f]{64}$' "
            "AND authoring_transcript_sha256 ~ '^[0-9a-f]{64}$' "
            "AND frozen_patch_sha256 ~ '^[0-9a-f]{64}$' "
            "AND changed_path_root ~ '^[0-9a-f]{64}$' "
            "AND final_tree_sha256 ~ '^[0-9a-f]{64}$' "
            "AND signature ~ '^[0-9a-f]{128}$'",
            name="coding_shadow_authoring_freezes_integrity_check",
        ),
        CheckConstraint(
            "authoring_transcript_object_key = "
            "'sha256/' || authoring_transcript_sha256 "
            "AND frozen_submission_object_key = 'sha256/' || frozen_patch_sha256",
            name="coding_shadow_authoring_freezes_object_keys_check",
        ),
        CheckConstraint(
            "task_count = 1 AND changed_path_count BETWEEN 0 AND 10000 "
            "AND changed_bytes BETWEEN 0 AND 1073741824 "
            "AND authoring_transcript_bytes BETWEEN 0 AND 536870912 "
            "AND authoring_event_count BETWEEN 0 AND 1000 "
            "AND (authoring_transcript_bytes = 0) = (authoring_event_count = 0)",
            name="coding_shadow_authoring_freezes_bounds_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_shadow_authoring_freezes_weight_ineligible",
        ),
        Index(
            "coding_shadow_authoring_freezes_run_created_idx",
            "run_row_id",
            "created_at",
        ),
    )


class CodingShadowResult(Base):
    """One immutable validator-signed repair result for a shadow ticket."""

    __tablename__ = "coding_shadow_results"

    result_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_row_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    resolved_count: Mapped[int] = mapped_column(Integer, nullable=False)
    repair_failure_count: Mapped[int] = mapped_column(Integer, nullable=False)
    infrastructure_count: Mapped[int] = mapped_column(Integer, nullable=False)
    invalid_count: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_integrity_count: Mapped[int] = mapped_column(Integer, nullable=False)
    control_plane_integrity_count: Mapped[int] = mapped_column(Integer, nullable=False)
    scoreable_task_count: Mapped[int] = mapped_column(Integer, nullable=False)
    repair_mean_micros: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "run_row_id", "task_count"],
            [
                "coding_shadow_tickets.ticket_id",
                "coding_shadow_tickets.run_row_id",
                "coding_shadow_tickets.task_count",
            ],
            ondelete="CASCADE",
            name="coding_shadow_results_ticket_fkey",
        ),
        UniqueConstraint("ticket_id", name="coding_shadow_results_ticket_key"),
        CheckConstraint(
            "run_evidence_sha256 ~ '^[0-9a-f]{64}$' AND signature ~ '^[0-9a-f]{128}$'",
            name="coding_shadow_results_integrity_check",
        ),
        CheckConstraint(
            "task_count BETWEEN 1 AND 100 "
            "AND resolved_count >= 0 AND repair_failure_count >= 0 "
            "AND infrastructure_count >= 0 AND invalid_count >= 0 "
            "AND candidate_integrity_count >= 0 "
            "AND control_plane_integrity_count >= 0 "
            "AND scoreable_task_count >= 0 "
            "AND repair_mean_micros BETWEEN 0 AND 1000000",
            name="coding_shadow_results_bounds_check",
        ),
        CheckConstraint(
            "resolved_count + repair_failure_count + infrastructure_count + "
            "invalid_count + candidate_integrity_count + "
            "control_plane_integrity_count = task_count "
            "AND scoreable_task_count = resolved_count + repair_failure_count + "
            "candidate_integrity_count",
            name="coding_shadow_results_counts_check",
        ),
        CheckConstraint(
            "(scoreable_task_count = 0 AND repair_mean_micros = 0) OR "
            "(scoreable_task_count > 0 AND repair_mean_micros = "
            "(resolved_count * 1000000) / scoreable_task_count)",
            name="coding_shadow_results_mean_check",
        ),
        CheckConstraint(
            "weight_eligible = false",
            name="coding_shadow_results_weight_ineligible",
        ),
        Index(
            "coding_shadow_results_run_created_idx",
            "run_row_id",
            "created_at",
        ),
    )


class Score(Base):
    """One validator's DittoBench score for one agent.

    The composite primary key ``(agent_id, validator_hotkey)`` keeps a
    single current score per validator per agent: a validator re-scoring
    the same agent (new ``run_id``) upserts this row rather than appending
    history. ``agent_id`` is a single-column FK to ``agents.agent_id`` with
    ``ON DELETE CASCADE`` because a score is derived data — deleting the
    agent discards its scores.

    Aggregates (``composite`` / ``tool_mean`` / ``memory_mean`` /
    ``median_ms`` / ``n``) are first-class columns so weight computation and
    leaderboards query them directly; ``details`` carries the optional
    per-case breakdown verbatim for audit/dispute. The platform records what
    the validator reports and never recomputes ``composite``.
    """

    __tablename__ = "scores"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """FK to ``agents.agent_id``. PK part 1."""

    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 hotkey of the reporting validator. PK part 2."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    """Benchmark semantics this signed score and its dataset were produced under.

    Defaults to the floor, not to 2. The old default predated any floor and is
    now guaranteed to violate ``scores_bench_version_floor``, so it could only
    ever have produced a runtime IntegrityError. Every production caller passes
    this explicitly -- ``upsert_score`` requires it -- so the default now serves
    only fixtures that do not care which era they are in.
    """

    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    """Scoring-engine run identifier (part of the value the signature is bound to)."""

    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The reporting validator's sr25519 signature over the score payload, hex
    encoded. Persisted so the exposed ledger is self-verifying. Nullable for rows
    written before the ledger migration."""

    payout_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The validator's optional payout receipt (#2661), hex sr25519 over
    ``ditto-score-payout:v1:{netuid}:{validator_hotkey}:{agent_id}:``
    ``{ticket_deadline}:{run_id}:{miner_hotkey}:{n}``. Verified at submit against
    the agent's miner hotkey, ``n`` and the configured netuid, then served on the
    ledger proof. ``NULL`` for validators before heartbeat protocol 37 and for
    every row written before the column existed."""

    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Dataset seed used for the run (anti-overfit reproducibility)."""

    composite: Mapped[float] = mapped_column(Float, nullable=False)
    """Aggregate benchmark score in [0, 1] (not recomputed by the platform)."""

    tool_mean: Mapped[float] = mapped_column(Float, nullable=False)
    """Mean tool accuracy in [0, 1]."""

    memory_mean: Mapped[float] = mapped_column(Float, nullable=False)
    """Mean memory recall in [0, 1]."""

    median_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    """Median per-case latency in milliseconds."""

    n: Mapped[int] = mapped_column(Integer, nullable=False)
    """Number of cases scored."""

    details: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    """Optional per-case breakdown ``{"per_case": [...]}`` for audit."""

    stderr_projection: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Database-derived JSON fold fields, preserving original types and nulls.

    A trigger derives this from details on inserts and relevant updates,
    including old application writers. SQL NULL means not yet backfilled;
    the ledger falls back to details only for those rows. Never wire authority.
    """

    gate_evidence: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Bench v13+ per-case gate notes and the run's shadow verdict.

    The typed projection (:class:`ditto.api_models.gate_evidence.StoredGateEvidence`)
    the platform builds at ingest from the scorer's advisory
    ``details.gate_evidence`` object and the per-case ``notes``. Kept beside
    ``details`` rather than inside it so the owner-only and operator read paths
    never have to open the answer-key-bearing blob. ``NULL`` below the v13 floor
    (``scores_gate_evidence_bench_floor``) and for a v13+ report from a scorer
    that emitted no gate telemetry.
    """

    dueling_season_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Bench v16+: the dueling season this score was produced in. Crown, rank
    and dethrone comparisons use only scores of the same season. NULL below
    the dueling floor (``scores_dueling_bench_floor``)."""

    dueling: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)
    """Bench v16+: the report's ``details.dueling`` aggregates (season, slice
    digest, owner key, datagen half, per-column ``n``/``sum``/``sum_sq``).
    Aggregates only: generator case text never leaves the scorer."""

    model_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Reader-model calls this run made, off the lease's inference grant.

    Denormalized at submit time from ``inference_grants``. That table is hot
    and short-retention (grants are pruned within days) while scores are
    permanent, so the join is not merely slow to reproduce later -- after
    pruning it is impossible. ``NULL`` means *not measured* (no grant existed
    for the lease), which is distinct from ``0`` meaning *measured, and the
    model was never called*.
    """

    model_prompt_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Prompt tokens the reader model was sent across this run."""

    model_completion_tokens: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    """Completion tokens the reader model produced across this run."""

    generated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """When the scoring engine produced the report (UTC)."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When this row was first inserted (UTC)."""

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    """When this row was last upserted (UTC)."""

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id", "bench_version", "validator_hotkey", name="scores_pkey"
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="scores_agent_id_fkey",
        ),
        CheckConstraint(
            "composite >= 0 AND composite <= 1",
            name="scores_composite_range_check",
        ),
        CheckConstraint(
            "tool_mean >= 0 AND tool_mean <= 1", name="scores_tool_mean_range_check"
        ),
        CheckConstraint(
            "memory_mean >= 0 AND memory_mean <= 1",
            name="scores_memory_mean_range_check",
        ),
        CheckConstraint("n >= 0", name="scores_n_check"),
        CheckConstraint("median_ms >= 0", name="scores_median_ms_check"),
        CheckConstraint("bench_version > 0", name="scores_bench_version_positive"),
        # The retired-era floor. Declared NOT VALID in the migration: the
        # historical v2-v6 rows stay readable, queryable and byte-identical,
        # while every INSERT and UPDATE from here on must be v7 or later. This
        # is the guarantee that no application bug can score a retired era --
        # see MIN_SCOREABLE_BENCH_VERSION.
        CheckConstraint("bench_version >= 7", name="scores_bench_version_floor"),
        # Gate evidence is a bench v13+ contract. A floor, not an equality, so
        # every later version keeps carrying it without another migration.
        CheckConstraint(
            "gate_evidence IS NULL OR bench_version >= 13",
            name="scores_gate_evidence_bench_floor",
        ),
        # Dueling seasons are a bench v16+ contract; a floor, not an equality.
        CheckConstraint(
            "(dueling_season_id IS NULL AND dueling IS NULL) OR bench_version >= 16",
            name="scores_dueling_bench_floor",
        ),
        Index("scores_agent_id_idx", "agent_id"),
        # Dashboard/ledger reads select one benchmark era before grouping or
        # ranking scores.  Keep the aggregate columns in the index so the
        # frequently-polled activity snapshot can stay index-only as older
        # benchmark eras accumulate.
        Index(
            "scores_bench_version_agent_composite_idx",
            "bench_version",
            "agent_id",
            "composite",
            "validator_hotkey",
            postgresql_include=["updated_at"],
        ),
        Index(
            "scores_bench_timeline_idx",
            "bench_version",
            "agent_id",
            "updated_at",
            "validator_hotkey",
            postgresql_include=["memory_mean", "composite", "n"],
        ),
    )


class ConfirmationScore(Base):
    """One append-only shared-seed rescore result: a top-5 confirmation ledger row.

    The continual top-5 shared-seed rescore lane
    (``docs/top5-rescore-lane.md``) re-scores each emission-set member on the
    **champion-anchored** CRN seed set. Unlike :class:`Score` (the authoritative
    k=3 record, one upserted row per validator), this ledger is **append-only**:
    one immutable row per ``(agent_id, validator_hotkey, bench_version, seed)``,
    inserted with ``ON CONFLICT DO NOTHING`` and **never UPDATEd or deleted**. The
    longer a champion reigns, the more rows accumulate — the record grows
    monotonically and every seed's score is kept forever (auditable, no
    destructive read-modify-write).

    The KOTH fold (and its ``koth.py`` platform mirror) read the paired evidence
    from this history — grouped by seed, lower-median across validators — so
    "more seeds" is just "more rows to median over". The authoritative k=3
    ``scores`` table is untouched: no 4th ticket, no 4th ``Score`` PK row, no
    change to finalization. This ledger is a separate, additive store.
    """

    __tablename__ = "confirmation_scores"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """FK to ``agents.agent_id``. Unique-key part 1."""

    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 hotkey of the reporting validator. Unique-key part 2."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """Benchmark semantics this signed rescore was produced under. Unique-key
    part 3 — the champion-anchored seed set is keyed on the major version."""

    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """The champion-anchored CRN seed the member was re-scored on. Unique-key
    part 4 — a validator contributes at most one composite per seed, immutably."""

    composite: Mapped[float] = mapped_column(Float, nullable=False)
    """Aggregate score in [0, 1] on this seed's dataset (as reported)."""

    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    """Scoring-engine run identifier for this seed's benchmark run."""

    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The reporting validator's sr25519 signature over the parent score payload,
    hex encoded, so the ledger row is self-verifying alongside the k=3 receipt."""

    dueling_season_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Bench v16+: the dueling season this rescore ran in (NULL below 16)."""

    dueling: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)
    """Bench v16+: this seed's ``details.dueling`` aggregates, which the
    pair-masked per-seed fold recomputes composites from (NULL below 16)."""

    v9_efficiency_token_total: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    """Prompt-plus-completion token cost for a protocol-19 single-seed
    continual retest, whose signed v9 base-evidence digest is bound into this
    row's signature. Populated for any bench epoch that carries that evidence
    stack (v9 and every version after it). Null for historical, multi-seed, and
    non-confirmation rows."""

    v9_efficiency_cost_eligible: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    """Cost-evidence state for curve-v3 averaging: true with a positive token
    total, false for an explicit integrity failure, null when no new cost
    authority was available. An explicit false fails the agent's factor closed."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When this immutable row was appended (UTC). Never updated."""

    void_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    """0 for the first result on a key; ``n`` for the re-run after ``n`` voids.

    Part of the primary key so an infrastructure re-run on the same
    ``(agent, version, validator, seed)`` appends instead of being dropped.
    See :class:`ConfirmationScoreVoid`.
    """

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            "seed",
            "void_generation",
            name="confirmation_scores_pkey",
        ),
        CheckConstraint(
            "void_generation >= 0", name="confirmation_scores_void_generation_check"
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="confirmation_scores_agent_id_fkey",
        ),
        CheckConstraint(
            "composite >= 0 AND composite <= 1",
            name="confirmation_scores_composite_range_check",
        ),
        CheckConstraint(
            "bench_version > 0", name="confirmation_scores_bench_version_positive"
        ),
        # Same retired-era floor as ``scores``, and for the same reason: this is
        # a score ledger too. Also NOT VALID, so the existing v6 confirmation
        # rows survive untouched.
        CheckConstraint(
            "bench_version >= 7", name="confirmation_scores_bench_version_floor"
        ),
        CheckConstraint("seed >= 0", name="confirmation_scores_seed_check"),
        CheckConstraint(
            "(v9_efficiency_cost_eligible IS NULL "
            "AND v9_efficiency_token_total IS NULL) OR "
            "(v9_efficiency_cost_eligible = false "
            "AND v9_efficiency_token_total IS NULL) OR "
            "(v9_efficiency_cost_eligible = true "
            "AND bench_version >= 9 AND v9_efficiency_token_total > 0)",
            name="confirmation_scores_efficiency_cost_check",
        ),
        Index("confirmation_scores_agent_version_idx", "agent_id", "bench_version"),
        # The post-outage sweep reads one version in acceptance order from a
        # keyset watermark (see OutageSweepRun).
        Index("confirmation_scores_version_created_idx", "bench_version", "created_at"),
    )


class ConfirmationScoreVoid(Base):
    """Append-only record that one continual-retest sample measured infrastructure.

    A void names the exact :class:`ConfirmationScore` row it sets aside
    (key, generation, run id and composite), why, the evidence and its digest,
    who or what applied it (``operator`` or the post-outage ``outage_sweep``),
    and the outage window when one is known. It is never updated or deleted.

    Every fold read (official composite, owner representative, retest cohort,
    crown and the validator ledger) excludes a voided row, which reopens that
    seed for the agent; the re-run is appended at ``void_generation + 1``. The
    score row itself is untouched, so the original is always auditable.
    """

    __tablename__ = "confirmation_score_voids"

    void_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    void_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    sample_kind: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    composite: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    evidence_digest: Mapped[str] = mapped_column(Text, nullable=False)
    """SHA-256 of the canonical (sorted-key, compact) JSON of ``evidence``."""
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    outage_started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    outage_ended_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            [
                "agent_id",
                "bench_version",
                "validator_hotkey",
                "seed",
                "void_generation",
            ],
            [
                "confirmation_scores.agent_id",
                "confirmation_scores.bench_version",
                "confirmation_scores.validator_hotkey",
                "confirmation_scores.seed",
                "confirmation_scores.void_generation",
            ],
            ondelete="CASCADE",
            name="confirmation_score_voids_sample_fkey",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            "seed",
            "void_generation",
            name="confirmation_score_voids_sample_key",
        ),
        CheckConstraint(
            "sample_kind IN ('continual_retest')",
            name="confirmation_score_voids_sample_kind_check",
        ),
        CheckConstraint(
            "source IN ('operator', 'outage_sweep')",
            name="confirmation_score_voids_source_check",
        ),
        CheckConstraint(
            "evidence_digest ~ '^[0-9a-f]{64}$'",
            name="confirmation_score_voids_evidence_digest_check",
        ),
        CheckConstraint(
            "length(btrim(reason)) >= 8",
            name="confirmation_score_voids_reason_check",
        ),
        CheckConstraint(
            "outage_ended_at IS NULL OR outage_started_at IS NOT NULL",
            name="confirmation_score_voids_outage_window_check",
        ),
        Index("confirmation_score_voids_agent_idx", "agent_id", "bench_version"),
        Index("confirmation_score_voids_created_idx", "created_at"),
    )


class OutageSweepRun(Base):
    """Append-only record of one post-outage automatic void sweep.

    Each run examines the active version's un-voided continual-retest samples
    accepted after the previous run's watermark, voids those whose serving
    grant meets the outage evidence gate (source ``outage_sweep``), and flags
    canonical ``scores`` rows accepted in the same range whose grant shows the
    same evidence. Canonical scores are only flagged, never replaced.

    The watermark is a keyset cursor: ``watermark_to`` plus, when the batch
    was full, the last examined row's key in ``watermark_to_key``. The next run
    resumes strictly after it. The JSON lists carry counts, ids and timestamps
    only: no prompt, answer or provider body.
    """

    __tablename__ = "outage_sweep_runs"

    sweep_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    finished_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    watermark_from: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    watermark_to: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    watermark_to_key: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Last examined sample's key when the batch was full; null once drained."""
    examined_count: Mapped[int] = mapped_column(Integer, nullable=False)
    voided_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False)
    voids: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    """One entry per void written: void id, sample key, run, grant, counts."""
    outage_windows: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    """Per qualifying grant: first and last outage-class failure."""
    canonical_flagged: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    """Canonical scores in range whose grant meets the evidence gate."""
    errors: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    """Samples skipped because examining them raised (key + error type)."""

    __table_args__ = (
        CheckConstraint(
            "examined_count >= 0 AND voided_count >= 0 AND error_count >= 0 "
            "AND voided_count + error_count <= examined_count",
            name="outage_sweep_runs_counts_check",
        ),
        CheckConstraint(
            "watermark_to >= watermark_from",
            name="outage_sweep_runs_watermark_check",
        ),
        CheckConstraint(
            "finished_at >= started_at",
            name="outage_sweep_runs_finished_check",
        ),
        Index("outage_sweep_runs_version_started_idx", "bench_version", "started_at"),
        Index("outage_sweep_runs_started_idx", "started_at"),
    )


class LedgerEpochSnapshot(Base):
    """One epoch-pinned validator ledger: the fold input for a chain epoch.

    ``GET /scoring/scores`` used to be a time-based read, so two validators
    polling one epoch apart -- or one ledger change apart -- folded different
    pools and Yuma clipped whichever side lost the stake vote. A pin freezes the
    exact ``LedgerEntry`` wire list, the fleet-synchronized mode markers and
    the burn share once per ``SubnetEpochIndex``; every validator that reads
    during that epoch receives the identical bytes (``ledger_digest``).

    Rows are **append-only and immutable**: a new epoch inserts a new row and
    nothing ever UPDATEs or deletes one, so a served pin can always be
    reproduced from stored data alone. ``champion_agent_id`` is the crown the
    Platform fold derived from this pin under its frozen modes;
    ``incumbent_agent_id`` is the previous pin's champion resolved into this
    pool through the owner family, which is what the incumbency mode hands the
    validator fold. ``champion_owner_root`` is internal (never on any wire) and
    exists only to resolve the next pin's incumbent.
    """

    __tablename__ = "ledger_epoch_snapshots"

    snapshot_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Chain ``SubnetEpochIndex`` the pin belongs to; unique per netuid."""

    last_epoch_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pinned_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Head block the schedule was read at when the pin was taken."""

    pinned_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    pinned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """When the pin was taken (UTC); the served ``generated_at``."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    entries: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    """The exact ``LedgerEntry`` wire list, JSON-serialized."""

    context: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    """Frozen mode markers, burn share and the policy/fleet keys behind them."""

    champion_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    champion_owner_root: Mapped[str | None] = mapped_column(Text, nullable=True)
    incumbent_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    ledger_digest: Mapped[str] = mapped_column(Text, nullable=False)
    """SHA-256 over the canonical JSON of ``entries`` plus the served markers."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "netuid", "epoch_index", name="ledger_epoch_snapshots_epoch_key"
        ),
        CheckConstraint(
            "epoch_index >= 0", name="ledger_epoch_snapshots_epoch_index_check"
        ),
        CheckConstraint(
            "pinned_block >= last_epoch_block",
            name="ledger_epoch_snapshots_pinned_block_check",
        ),
        CheckConstraint(
            "length(ledger_digest) = 64", name="ledger_epoch_snapshots_digest_check"
        ),
        Index(
            "ledger_epoch_snapshots_recent_idx",
            "netuid",
            text("epoch_index DESC"),
        ),
    )


class ConfirmationSeedAnchor(Base):
    """The finalized chain block one champion's confirmation seed family is bound to.

    From ``CRN_BLOCK_BINDING_MIN_BENCH_VERSION`` (bench v13) the champion-anchored
    CRN seeds (:mod:`ditto.api_server.crn`) hash one input a miner cannot know
    when they submit: the hash of ``anchor_block = ready_block + Δ``, read only
    once that height is **finalized**. One row per ``(champion, bench_version)``
    reign (``(champion, bench_version, season)`` from the dueling floor),
    created at the first continual-retest claim of the reign with the hash
    still null (the finality wait), then pinned exactly once. The row is
    append-only after the pin: the family it names is what validators already
    scored, so a re-pin would tear every recorded wave.

    Legacy versions never get a row: their family stays the unbound derivation.
    """

    __tablename__ = "confirmation_seed_anchors"

    champion_agent_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    """The reign's champion: the agent id the seed family is anchored on."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """Major benchmark version the family is scoped to."""

    season_key: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        nullable=False,
        server_default=text("'00000000-0000-0000-0000-000000000000'::uuid"),
    )
    """Bench v16+: the dueling season this reign anchor belongs to, so every
    season rotation starts a fresh confirmation family per ``(champion,
    bench_version, season)``. The nil UUID below the dueling floor (one anchor
    per reign) and at v16+ while no season has opened."""

    ready_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """``B_ready``: the latest block when the reign first asked for a seed."""

    anchor_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """``B_ready + Δ``: the height whose finalized hash binds the family."""

    anchor_block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Lowercase ``0x``-prefixed hash of :attr:`anchor_block`, null until that
    height is finalized. The derivation input, so anyone can re-derive."""

    pinned_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When the finalized hash was pinned (UTC); null while waiting."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "champion_agent_id",
            "bench_version",
            "season_key",
            name="confirmation_seed_anchors_pkey",
        ),
        CheckConstraint(
            "season_key = '00000000-0000-0000-0000-000000000000'::uuid "
            "OR bench_version >= 16",
            name="confirmation_seed_anchors_season_floor",
        ),
        ForeignKeyConstraint(
            ["champion_agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="confirmation_seed_anchors_champion_fkey",
        ),
        CheckConstraint(
            "bench_version > 0",
            name="confirmation_seed_anchors_bench_version_positive",
        ),
        CheckConstraint(
            "ready_block >= 0 AND anchor_block > ready_block",
            name="confirmation_seed_anchors_block_order_check",
        ),
        CheckConstraint(
            "anchor_block_hash IS NULL OR anchor_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="confirmation_seed_anchors_hash_check",
        ),
        CheckConstraint(
            "(anchor_block_hash IS NULL) = (pinned_at IS NULL)",
            name="confirmation_seed_anchors_pin_check",
        ),
        Index(
            "confirmation_seed_anchors_version_idx",
            "bench_version",
            "anchor_block",
        ),
    )


class EfficiencyCohortSnapshot(Base):
    """One frozen relative token-efficiency cohort (bench_version >= 7).

    The platform-side relative bonus (:mod:`ditto.api_server.efficiency`)
    freezes, once per efficiency epoch, the quality-qualified lineage-deduped
    cohort for a ``(bench_version, run_size)`` board together with its robust
    reference statistics (nearest-rank P25 frontier + median zero point) and
    the quality floors in force. Rows are **append-only and immutable**: a new
    epoch inserts a new row; nothing ever UPDATEs or deletes one, so every
    published bonus stays reproducible from stored data alone. The
    deterministic validator composite is never derived from or affected by
    this table.
    """

    __tablename__ = "efficiency_cohort_snapshots"

    snapshot_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    """Client-generated UUID; referenced by ``efficiency_bonuses`` rows."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """Benchmark contract the cohort was drawn from (always >= 7)."""

    run_size: Mapped[str] = mapped_column(Text, nullable=False)
    """Generator profile of the cohort's runs (``full`` for ranked boards)."""

    epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Platform efficiency epoch ordinal (fixed UTC windows since the Unix
    epoch; see :func:`ditto.api_server.efficiency.epoch_index_for`)."""

    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    """Whether the cohort met ``n_min`` after lineage dedupe. Inactive
    snapshots freeze the observation but award no bonus."""

    cohort_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    """Top-N cap on cohort membership in force at freeze time."""

    n_min: Mapped[int] = mapped_column(Integer, nullable=False)
    """Minimum deduped cohort size required for activation."""

    bonus_cap: Mapped[float] = mapped_column(Float, nullable=False)
    """Tier-1 maximum bonus fraction (``B_max``) frozen for this epoch: the
    value the curve reaches at the P25 frontier."""

    curve_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    """Bonus-curve policy this snapshot was frozen under
    (:data:`ditto.api_server.efficiency.CURVE_VERSION_SINGLE_TIER` /
    ``CURVE_VERSION_TWO_TIER``). Stored so a historical snapshot reproduces
    its bonuses under ITS policy forever, regardless of later curve changes."""

    deep_bonus_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Tier-2 saturation cap frozen for this epoch (two-tier curve only):
    the flat bonus at or below the deep frontier. ``>= bonus_cap``, <= 0.10.
    Null under the single-tier policy."""

    deep_frontier_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Deep frontier as a fraction of the P25 reference (two-tier curve
    only), in (0, 1). Null under the single-tier policy."""

    factor_alpha: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Exponent applied to the reference/agent token-cost ratio by a
    factor curve (v3/v4). Null for legacy v1/v2 snapshots."""

    minimum_factor: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Lower multiplier bound frozen for a factor-curve snapshot. Curve v3
    applies it; v4 records it. Null for legacy v1/v2 snapshots."""

    maximum_factor: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Upper multiplier bound frozen for a factor-curve snapshot. Curve v3
    applies it; v4 records it. Null for legacy v1/v2 snapshots."""

    quality_floor: Mapped[float] = mapped_column(Float, nullable=False)
    """Composite floor (``Q_min``) applied at freeze time."""

    memory_floor: Mapped[float] = mapped_column(Float, nullable=False)
    """Memory-mean floor (``M_min``) applied at freeze time, so a harness
    cannot buy efficiency by sacrificing the memory half."""

    reference_p25_tokens: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Efficient-quartile frontier (nearest-rank P25 of cohort audited chat
    token totals); null while inactive."""

    reference_median_tokens: Mapped[float | None] = mapped_column(Float, nullable=True)
    """Cohort median of audited chat token totals (the zero-bonus point);
    null while inactive."""

    members: Mapped[list | None] = mapped_column(_JSON_VARIANT, nullable=True)
    """Frozen cohort membership: a list of ``{agent_id, miner_hotkey,
    lineage_key, composite, memory_mean, token_total, first_seen,
    collapsed_agent_ids}`` dicts, the full audit record a bonus is reproducible
    from. ``first_seen`` is absent on legacy snapshots and present on every new
    one. Lineage keys are moderation-adjacent digests; public projections expose
    only opaque group ordinals, never the raw keys."""

    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When this immutable snapshot was frozen (UTC). Never updated."""

    __table_args__ = (
        UniqueConstraint(
            "bench_version",
            "run_size",
            "epoch_index",
            name="efficiency_cohort_snapshots_epoch_key",
        ),
        # Redundant with snapshot_id's PK for uniqueness, but deliberately
        # names the exact referenced column set used by the assignment
        # identity FK below. This lets Postgres enforce that a bonus cannot
        # point at a snapshot from another benchmark or epoch.
        UniqueConstraint(
            "snapshot_id",
            "bench_version",
            "epoch_index",
            name="efficiency_cohort_snapshots_assignment_identity_key",
        ),
        CheckConstraint(
            "bench_version >= 7",
            name="efficiency_cohort_snapshots_bench_version_check",
        ),
        CheckConstraint(
            "bonus_cap > 0 AND bonus_cap <= 0.1",
            name="efficiency_cohort_snapshots_cap_check",
        ),
        CheckConstraint(
            "deep_bonus_cap IS NULL OR "
            "(deep_bonus_cap >= bonus_cap AND deep_bonus_cap <= 0.1)",
            name="efficiency_cohort_snapshots_deep_cap_check",
        ),
        CheckConstraint(
            "deep_frontier_ratio IS NULL OR "
            "(deep_frontier_ratio > 0 AND deep_frontier_ratio < 1)",
            name="efficiency_cohort_snapshots_deep_frontier_check",
        ),
        CheckConstraint(
            "curve_version >= 1",
            name="efficiency_cohort_snapshots_curve_version_check",
        ),
        CheckConstraint(
            "(curve_version IN (1, 2) AND factor_alpha IS NULL "
            "AND minimum_factor IS NULL AND maximum_factor IS NULL) OR "
            "(curve_version = 3 AND bench_version >= 9 "
            "AND deep_bonus_cap IS NULL AND deep_frontier_ratio IS NULL "
            "AND factor_alpha > 0 AND factor_alpha <= 1 "
            "AND minimum_factor >= 0.85 AND minimum_factor <= 1 "
            "AND maximum_factor >= 1 AND maximum_factor <= 1.1) OR "
            "(curve_version = 4 AND bench_version >= 9 "
            "AND deep_bonus_cap IS NULL AND deep_frontier_ratio IS NULL "
            "AND factor_alpha > 0 AND factor_alpha <= 1 "
            "AND minimum_factor > 0 AND minimum_factor <= 1 "
            "AND maximum_factor >= 1 AND maximum_factor <= 100 "
            "AND minimum_factor <= maximum_factor)",
            name="efficiency_cohort_snapshots_factor_parameters_check",
        ),
        CheckConstraint("n_min >= 2", name="efficiency_cohort_snapshots_n_min_check"),
        Index(
            "efficiency_cohort_snapshots_board_idx",
            "bench_version",
            "run_size",
            "epoch_index",
        ),
    )


class EfficiencyBonus(Base):
    """One agent's frozen relative token-efficiency adjustment (version >= 7).

    Insert-once per ``(agent_id, bench_version, epoch_index)``: assigned against
    the frozen cohort snapshot of that epoch (strictly-upside zero rows included,
    so "no bonus" is as frozen as "5%") and **never updated**, so a published
    effective score can never drift. Legacy curves derive
    ``effective_composite = composite * (1 + bonus)``; bounded curve v3 derives
    downside as ``composite * factor`` and upside against the remaining quality
    headroom. The validator's base composite is never modified.

    The key carries ``epoch_index`` because the bonus is *relative*: it is a
    position against a cohort's token distribution, and that distribution moves.
    Without the epoch in the key the row was insert-once per bench version
    FOREVER, so an agent that became more efficient could never earn a better
    bonus, and an agent measured mid-transition kept that measurement for the
    life of the contract. That happened at 04:43Z on 2026-07-26, part-way
    through the 4M -> 25M token-budget change.

    ``bench_version`` stays in the key and stays load-bearing: a bonus earned
    under one benchmark contract is meaningless under another (different
    dataset, different difficulty, different token profile). Epoch scoping is
    strictly *inside* version scoping, not a replacement for it.

    Recomputation is additive, never destructive. A new epoch writes a NEW row;
    prior epochs' rows are untouched, so ``/public/efficiency/snapshots/{id}``
    stays immutable and the audit trail is complete. The sole compatibility
    exception is a curve-v3 ``factor IS NULL, bonus = 0`` placeholder written
    by the immediately previous binary during deploy/rollback: it carries no
    scoring authority and may be promoted once to a signed factor by the v3
    writer. A database trigger neutralizes that old writer and rejects factors
    attached to legacy snapshots.
    """

    __tablename__ = "efficiency_bonuses"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """FK to ``agents.agent_id``. PK part 1."""

    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """Benchmark contract of the bonused board. PK part 2."""

    epoch_index: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    """The epoch this bonus was computed in. PK part 3.

    Mirrors ``EfficiencyCohortSnapshot.epoch_index``, which has always carried
    it -- the asymmetry between the two tables was the defect. Backfilled from
    the referenced snapshot, so historical rows keep the epoch they were really
    assigned in rather than collapsing to zero.
    """

    snapshot_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """The frozen cohort snapshot this bonus was computed against (the
    ``bonus_reference`` provenance pointer)."""

    token_total: Mapped[float | None] = mapped_column(Float, nullable=True)
    """The audited chat token total the bonus was computed from (median of
    the quorum's complete relay-metered totals); null when no quorum row
    carried complete audited usage (bonus is then necessarily 0)."""

    bonus: Mapped[float] = mapped_column(Float, nullable=False)
    """The frozen legacy additive bonus fraction in ``[0, 0.1]``; never
    negative. Bounded-factor rows keep this compatibility column at zero."""

    factor: Mapped[float | None] = mapped_column(Float, nullable=True)
    """The frozen efficiency multiplier. Curve v3 stays in ``[0.85, 1.10]``;
    curve v4 is any finite positive value. Null for legacy v1/v2 bonus rows."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When this immutable row was assigned (UTC). Never updated."""

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id",
            "bench_version",
            "epoch_index",
            name="efficiency_bonuses_pkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="efficiency_bonuses_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["snapshot_id"],
            ["efficiency_cohort_snapshots.snapshot_id"],
            name="efficiency_bonuses_snapshot_id_fkey",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "bench_version", "epoch_index"],
            [
                "efficiency_cohort_snapshots.snapshot_id",
                "efficiency_cohort_snapshots.bench_version",
                "efficiency_cohort_snapshots.epoch_index",
            ],
            name="efficiency_bonuses_snapshot_identity_fkey",
        ),
        CheckConstraint(
            "bonus >= 0 AND bonus <= 0.1", name="efficiency_bonuses_bonus_range_check"
        ),
        CheckConstraint(
            "factor IS NULL OR (bench_version >= 9 "
            "AND bonus = 0 AND token_total IS NOT NULL AND token_total > 0 "
            "AND token_total < 'Infinity'::double precision "
            "AND factor > 0 AND factor < 'Infinity'::double precision)",
            name="efficiency_bonuses_factor_range_check",
        ),
        CheckConstraint(
            "bench_version >= 7", name="efficiency_bonuses_bench_version_check"
        ),
        CheckConstraint(
            "epoch_index >= 0", name="efficiency_bonuses_epoch_index_check"
        ),
        Index("efficiency_bonuses_snapshot_idx", "snapshot_id"),
        # The fold and the board both ask "this agent, this version, this
        # epoch", which the PK already serves. This one serves the other
        # direction: sweep one epoch's whole board.
        Index("efficiency_bonuses_epoch_idx", "bench_version", "epoch_index"),
    )


class BenchmarkDataset(Base):
    """Immutable dataset pin for one agent and benchmark version."""

    __tablename__ = "benchmark_datasets"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    run_size: Mapped[str] = mapped_column(Text, nullable=False)
    seed_block: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seed_block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id", "bench_version", name="benchmark_datasets_pkey"
        ),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        CheckConstraint("bench_version > 0", name="benchmark_dataset_version_positive"),
        CheckConstraint("length(sha256) = 64", name="benchmark_dataset_sha_length"),
    )


class BenchmarkRollout(Base):
    """Durable benchmark transition snapshot; there is at most one open row."""

    __tablename__ = "benchmark_rollouts"

    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    from_version: Mapped[int] = mapped_column(Integer, nullable=False)
    desired_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    cohort_size: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    rescore_cohort_target: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default=text("10")
    )
    """How many inherited agents this rollout set out to rescore.

    Frozen from the operator setting
    (``queue_policy_settings_revisions.settings.rescore_cohort_size``) at
    START and never rewritten, so a later revision cannot resize an in-flight
    rollout and a historical rollout stays explainable. ``cohort_size`` is how
    many members were actually qualified; this is the size that was aimed for.
    """
    priority_cohort_target: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    """How many top inherited positions must hold a target-version quorum here.

    Frozen from ``queue_policy_settings_revisions.settings.priority_cohort_size``
    at START, for the same reason as ``rescore_cohort_target``: this is the gate
    that decides when the rollout may take ledger authority, and re-gating a
    transition already in flight would move the finish line underneath it.

    Distinct from ``ditto.db.queries.benchmark_rollout.PRIORITY_COHORT_SIZE``,
    which stays a constant. That constant serves two fused meanings -- the
    rollout activation gate AND the KOTH top-five emission set. Only the former
    is queue policy; the latter is a consensus quantity that must keep matching
    ``MIN_DESIRED_AUTHORITY_AGENTS``. This column is the tunable half, and the
    constant remains its floor.
    """
    blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint("from_version > 0", name="benchmark_rollout_from_positive"),
        CheckConstraint(
            "desired_version > from_version", name="benchmark_rollout_forward"
        ),
        # No new rollout may ever target a retired era. Combined with
        # ``benchmark_rollout_forward`` above (desired > from) this also pins
        # ``from_version`` at 6 or higher for any NEW row, so the only rollout
        # this table can still open is one that ends at v7 or later.
        #
        # NOT VALID in the migration: the six historical rows -- including the
        # v6->v7 transition whose ``from_version`` is 6 -- stay exactly as they
        # are, because they are the audit trail of how the fleet got here.
        CheckConstraint("desired_version >= 7", name="benchmark_rollout_desired_floor"),
        CheckConstraint(
            # Retain the historical storage bound for rollout snapshots created
            # before new transitions were narrowed to ten members.
            "cohort_size BETWEEN 5 AND 25",
            name="benchmark_rollout_bounded_members",
        ),
        CheckConstraint(
            # Same storage ceiling as cohort_size: an operator may widen the
            # target from the default ten up to twenty-five, never past it.
            # Deliberately NOT related to cohort_size by a constraint --
            # pre-existing 11-25 member rollouts backfilled a target that is
            # their own size, and an in-flight rollout is legitimately below it.
            "rescore_cohort_target BETWEEN 5 AND 25",
            name="benchmark_rollout_bounded_rescore_target",
        ),
        CheckConstraint(
            # Floor is the KOTH emission-set size: a priority gate below five
            # would let the ledger flip to the desired version with fewer
            # recipients than the emission split expects. Ceiling is the same
            # storage bound as the rescore target. Deliberately NOT constrained
            # to be <= rescore_cohort_target in SQL: the wire model already
            # rejects that combination, and a CHECK spanning both columns would
            # make backfilling a legacy 11-25-member rollout order-dependent.
            "priority_cohort_target BETWEEN 5 AND 25",
            name="benchmark_rollout_bounded_priority_target",
        ),
        CheckConstraint(
            # 'superseded' is terminal: an operator abandoned the rollout before
            # activation. The partial open index below excludes it, so it frees
            # the single open slot.
            "status IN ('collecting', 'blocked_ineligible', 'activated', 'superseded')",
            name="benchmark_rollout_status",
        ),
        Index(
            "benchmark_rollouts_one_open_idx",
            text("(1)"),
            unique=True,
            postgresql_where=text("status IN ('collecting', 'blocked_ineligible')"),
            sqlite_where=text("status IN ('collecting', 'blocked_ineligible')"),
        ),
        Index(
            "benchmark_rollouts_transition_idx",
            "from_version",
            "desired_version",
            unique=True,
        ),
    )


class BenchmarkRolloutMember(Base):
    """An agent qualified during a rolling benchmark activation."""

    __tablename__ = "benchmark_rollout_members"

    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    frozen_composite: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("rollout_id", "agent_id"),
        UniqueConstraint("rollout_id", "position"),
        ForeignKeyConstraint(
            ["rollout_id"], ["benchmark_rollouts.rollout_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        CheckConstraint("position > 0", name="benchmark_member_position"),
    )


class BenchmarkRolloutCarryover(Base):
    """A previous-generation submission the new benchmark era adopted.

    Deliberately a **separate table** from :class:`BenchmarkRolloutMember`
    rather than a ``kind`` discriminator on it. Every existing query that counts
    or lists rollout members treats "row in ``benchmark_rollout_members``" as
    "inherited rescore cohort": ``cohort_size``, ``rollout_cohort_complete``,
    ``rollout_cohort_score_complete``, ``_validate_frozen_members``,
    ``rollout_state``'s member list, ``active_bench_version``,
    ``authority_selection_state``, and ``issue_rollout_ticket``. A discriminator
    would require a ``kind`` filter on every one of them, and missing a single
    filter would silently re-gate an open rollout's activation on agents that
    were never part of its cohort. A separate table cannot be accidentally
    included by any of those queries.

    The row is the sole admission credential for a carried-over submission (see
    ``ditto.db.queries.benchmark_admission.benchmark_admission_predicate``), and
    it is only ever written in the same transaction that pins the agent's
    desired-version :class:`BenchmarkDataset`. That is what makes admission and
    dataset generation inseparable rather than merely coordinated.
    """

    __tablename__ = "benchmark_rollout_carryover"

    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    """1-based adoption order, so the operator cap is auditable after the fact."""
    frozen_score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    """Prior-era accepted score count at adoption time, for audit."""
    frozen_owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    """The owner key this row was deduped under (``coldkey:``/``hotkey:``)."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("rollout_id", "agent_id"),
        UniqueConstraint("rollout_id", "position"),
        ForeignKeyConstraint(
            ["rollout_id"], ["benchmark_rollouts.rollout_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        CheckConstraint("position > 0", name="benchmark_carryover_position"),
        CheckConstraint(
            "frozen_score_count BETWEEN 0 AND 2",
            name="benchmark_carryover_frozen_score_count",
        ),
    )


class BenchSwitchSettlement(Base):
    """The one pass that settles unfinished uploads after a bench switch.

    Written when a rollout activates, in the same transaction. A rollout without
    a row (every one activated before this table existed) is never settled.
    """

    __tablename__ = "bench_switch_settlements"

    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    claimed_until: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """Another process is rendering datasets for this settlement until then."""
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["rollout_id"],
            ["benchmark_rollouts.rollout_id"],
            ondelete="CASCADE",
            name="bench_switch_settlements_rollout_id_fkey",
        ),
    )


class BenchSwitchDecision(Base):
    """What a bench switch did with one upload that was still waiting.

    ``carried``: it moved to the new bench for free. ``closed``: it did not, and
    ``reason`` is what the miner sees. ``needs_credit``: it had a right to move
    but could not, so an operator decides about an upload credit.
    """

    __tablename__ = "bench_switch_decisions"

    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    """Scores it had on the closed bench. They are kept as they are."""
    owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["rollout_id"],
            ["bench_switch_settlements.rollout_id"],
            ondelete="CASCADE",
            name="bench_switch_decisions_rollout_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="bench_switch_decisions_agent_id_fkey",
        ),
        CheckConstraint(
            "(outcome = 'carried' AND reason = 'no_fair_try') OR "
            "(outcome = 'closed' AND reason IN "
            "('agent_failure', 'replaced_by_newer_upload')) OR "
            "(outcome = 'needs_credit' AND reason IN "
            "('carryover_full', 'cannot_run_on_new_bench'))",
            name="bench_switch_decisions_outcome_check",
        ),
        CheckConstraint(
            "score_count >= 0", name="bench_switch_decisions_score_count_check"
        ),
        Index("bench_switch_decisions_agent_id_idx", "agent_id"),
    )


class BenchmarkRolloutAudit(Base):
    """Append-only operator/public-safe history for benchmark transitions."""

    __tablename__ = "benchmark_rollout_audit"

    audit_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    event: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["rollout_id"], ["benchmark_rollouts.rollout_id"], ondelete="CASCADE"
        ),
        Index("benchmark_rollout_audit_history_idx", "rollout_id", "recorded_at"),
    )


class ValidatorHeartbeat(Base):
    """Latest signed build and runtime heartbeat for one validator hotkey."""

    __tablename__ = "validator_heartbeats"

    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    software_version: Mapped[str] = mapped_column(Text, nullable=False)
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False)
    code_digest: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    active_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    first_seen_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    system_metrics: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    benchmark_progress: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    benchmark_progress_reported: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    benchmark_progress_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    capabilities: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    stack: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    stack_health: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    updater_status: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    weights_fold: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    host_specs: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    cathedral_verifier: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    """Protocol-38 Cathedral verifier state (mode, counts); null before v38."""
    """Which pinned ledger the validator last folded (heartbeat protocol v27)."""
    benchmark_capacity: Mapped[dict | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    confirmation_progress: Mapped[list | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    # The slots the validator's SIGNED capacity claimed as busy, recorded before
    # the ticket-confirmation filter in ``_validated_heartbeat_work`` narrows
    # ``benchmark_capacity`` to work the ledger could confirm. A slot can be
    # genuinely occupied and still fail confirmation (a re-issued lease moves the
    # deadline the validator cached, so the exact-deadline lookup misses), and
    # ``benchmark_capacity`` alone cannot tell "this slot is free" apart from
    # "this slot's progress did not confirm". Only ever used to REFUSE a
    # revocation, never to grant work or accept a score, so an over-broad claim
    # costs the validator its own throughput and nothing else.
    # Shape: ``[{"slot_id": "slot-0", "agent_id": "<uuid>"}, ...]``.
    claimed_slots: Mapped[list | None] = mapped_column(_JSON_VARIANT, nullable=True)
    reported_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    seen_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "length(software_version) BETWEEN 1 AND 64",
            name="validator_heartbeats_software_version_length_check",
        ),
        CheckConstraint(
            "protocol_version > 0",
            name="validator_heartbeats_protocol_version_check",
        ),
        CheckConstraint(
            "length(code_digest) = 64",
            name="validator_heartbeats_code_digest_length_check",
        ),
        CheckConstraint(
            "state IN ('polling', 'running_benchmark', 'updating_weights', "
            "'idle', 'error', 'paused')",
            name="validator_heartbeats_state_check",
        ),
        CheckConstraint(
            "length(signature) = 128",
            name="validator_heartbeats_signature_length_check",
        ),
        ForeignKeyConstraint(
            ["active_agent_id"],
            ["agents.agent_id"],
            ondelete="SET NULL",
            name="validator_heartbeats_active_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["benchmark_progress_agent_id"],
            ["agents.agent_id"],
            ondelete="SET NULL",
            name="validator_heartbeats_benchmark_progress_agent_id_fkey",
        ),
        Index("validator_heartbeats_seen_at_idx", "seen_at"),
        Index(
            "validator_heartbeats_active_agent_idx",
            "active_agent_id",
            postgresql_where=text("active_agent_id IS NOT NULL"),
        ),
    )


class ScreenerHeartbeat(Base):
    """Latest signed runtime and host-health report for one screener instance.

    Keyed by (screener_hotkey, instance_id): the prod fleet shares one hotkey,
    so instance_id (the worker's GCE instance name) is what keeps each worker a
    distinct row instead of collapsing the fleet into one. Pre-v3 workers that
    send no instance_id are stored under the ``"legacy"`` sentinel.
    """

    __tablename__ = "screener_heartbeats"

    screener_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    instance_id: Mapped[str] = mapped_column(
        Text, primary_key=True, server_default="legacy"
    )
    software_version: Mapped[str] = mapped_column(Text, nullable=False)
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    active_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    first_seen_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    system_metrics: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    reported_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    seen_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "length(software_version) BETWEEN 1 AND 64",
            name="screener_heartbeats_software_version_length_check",
        ),
        CheckConstraint(
            "length(instance_id) BETWEEN 1 AND 63",
            name="screener_heartbeats_instance_id_length_check",
        ),
        CheckConstraint(
            "protocol_version > 0",
            name="screener_heartbeats_protocol_version_check",
        ),
        CheckConstraint(
            "policy_version > 0",
            name="screener_heartbeats_policy_version_check",
        ),
        CheckConstraint(
            "state IN ('polling', 'screening', 'error', 'paused')",
            name="screener_heartbeats_state_check",
        ),
        CheckConstraint(
            "length(signature) = 128",
            name="screener_heartbeats_signature_length_check",
        ),
        ForeignKeyConstraint(
            ["active_agent_id"],
            ["agents.agent_id"],
            ondelete="SET NULL",
            name="screener_heartbeats_active_agent_id_fkey",
        ),
        Index("screener_heartbeats_seen_at_idx", "seen_at"),
        Index(
            "screener_heartbeats_active_agent_idx",
            "active_agent_id",
            postgresql_where=text("active_agent_id IS NOT NULL"),
        ),
    )


class ScreenerNodeBootstrapGrant(Base):
    """One short-lived, single-use controller-minted enrollment capability."""

    __tablename__ = "screener_node_bootstrap_grants"

    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_resource_id: Mapped[str] = mapped_column(Text, nullable=False)
    controller_epoch: Mapped[str] = mapped_column(Text, nullable=False)
    image_reference: Mapped[str | None] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    registration_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="screener_node_bootstrap_grants_environment_check",
        ),
        CheckConstraint(
            "length(node_id) BETWEEN 1 AND 63",
            name="screener_node_bootstrap_grants_node_id_length_check",
        ),
        CheckConstraint(
            "provider IN ('gcp', 'targon', 'hetzner', 'aws', 'home', 'test')",
            name="screener_node_bootstrap_grants_provider_check",
        ),
        CheckConstraint(
            "length(token_hash) = 64",
            name="screener_node_bootstrap_grants_token_hash_check",
        ),
        CheckConstraint(
            "image_reference IS NULL OR image_reference ~ "
            "'^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'",
            name="screener_node_bootstrap_grants_image_reference_check",
        ),
        Index("screener_node_bootstrap_grants_node_idx", "node_id", "created_at"),
    )


class ScreenerNode(Base):
    """A uniquely enrolled worker with revocable, rotating authority."""

    __tablename__ = "screener_nodes"

    environment: Mapped[str] = mapped_column(Text, nullable=False)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_resource_id: Mapped[str] = mapped_column(Text, nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    previous_token_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_token_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_refresh_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    token_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    verification_replay_capacity: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    image_reference: Mapped[str | None] = mapped_column(Text)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    rotated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    status_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="screener_nodes_environment_check",
        ),
        CheckConstraint(
            "length(node_id) BETWEEN 1 AND 63",
            name="screener_nodes_node_id_length_check",
        ),
        CheckConstraint(
            "provider IN ('gcp', 'targon', 'hetzner', 'aws', 'home', 'test')",
            name="screener_nodes_provider_check",
        ),
        CheckConstraint(
            "length(token_hash) = 64", name="screener_nodes_token_hash_check"
        ),
        CheckConstraint(
            "previous_token_hash IS NULL OR length(previous_token_hash) = 64",
            name="screener_nodes_previous_token_hash_check",
        ),
        CheckConstraint(
            "status IN ('active', 'draining', 'quarantined', 'revoked')",
            name="screener_nodes_status_check",
        ),
        CheckConstraint(
            "verification_replay_capacity BETWEEN 0 AND 4",
            name="screener_nodes_replay_capacity_check",
        ),
        CheckConstraint(
            "capacity BETWEEN 1 AND 16", name="screener_nodes_capacity_check"
        ),
        CheckConstraint(
            "image_reference IS NULL OR image_reference ~ "
            "'^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'",
            name="screener_nodes_image_reference_check",
        ),
        Index("screener_nodes_provider_status_idx", "provider", "status"),
        UniqueConstraint(
            "environment",
            "provider",
            "provider_resource_id",
            name="screener_nodes_provider_resource_key",
        ),
    )


class ScreenerReplayProcessKey(Base):
    """Operator-pinned public key for one independent node's replay worker."""

    __tablename__ = "screener_replay_process_keys"

    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    instance_id: Mapped[str] = mapped_column(Text, nullable=False)
    public_key_hex: Mapped[str] = mapped_column(Text, nullable=False)
    key_sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "length(public_key_hex) = 64", name="srpk_public_key_hex_length_check"
        ),
        CheckConstraint("length(key_sha256) = 64", name="srpk_key_sha256_length_check"),
        CheckConstraint("revision > 0", name="srpk_revision_check"),
        CheckConstraint("status IN ('active', 'revoked')", name="srpk_status_check"),
        ForeignKeyConstraint(["node_id"], ["screener_nodes.node_id"]),
        Index(
            "srpk_one_active_instance_idx",
            "node_id",
            "instance_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )


class ScreenerReplayProcessNonce(Base):
    """Durable once-only process proof nonce, scoped to one registered key."""

    __tablename__ = "screener_replay_process_nonces"

    key_sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    nonce: Mapped[str] = mapped_column(Text, primary_key=True)
    consumed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        CheckConstraint("length(nonce) = 32", name="srpn_nonce_length_check"),
        ForeignKeyConstraint(
            ["key_sha256"], ["screener_replay_process_keys.key_sha256"]
        ),
        Index("srpn_consumed_at_idx", "consumed_at"),
    )


class ScreenerCapacitySnapshot(Base):
    """Latest fenced capacity-reconciler state for one environment."""

    __tablename__ = "screener_capacity_snapshots"

    environment: Mapped[str] = mapped_column(Text, primary_key=True)
    controller_epoch: Mapped[str] = mapped_column(Text, nullable=False)
    controller_source_sha: Mapped[str] = mapped_column(Text, nullable=False)
    provider_settings_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    provider_ready: Mapped[bool] = mapped_column(Boolean, nullable=False)
    controller_heartbeat_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    controller_lease_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    runnable_backlog: Mapped[int] = mapped_column(Integer, nullable=False)
    active_leases: Mapped[int] = mapped_column(Integer, nullable=False)
    desired_slots: Mapped[int] = mapped_column(Integer, nullable=False)
    global_cap: Mapped[int] = mapped_column(Integer, nullable=False)
    targon_capability: Mapped[str] = mapped_column(Text, nullable=False)
    targon_available: Mapped[int] = mapped_column(Integer, nullable=False)
    targon_healthy: Mapped[int] = mapped_column(Integer, nullable=False)
    targon_pending: Mapped[int] = mapped_column(Integer, nullable=False)
    targon_draining: Mapped[int] = mapped_column(Integer, nullable=False)
    gce_target: Mapped[int] = mapped_column(Integer, nullable=False)
    gce_healthy: Mapped[int] = mapped_column(Integer, nullable=False)
    gce_pending: Mapped[int] = mapped_column(Integer, nullable=False)
    gce_draining: Mapped[int] = mapped_column(Integer, nullable=False)
    fallback_reason: Mapped[str | None] = mapped_column(Text)
    last_provider_success_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    last_provider_error_code: Mapped[str | None] = mapped_column(Text)
    last_provider_error_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "targon_capability IN ('go', 'nogo', 'unknown')",
            name="screener_capacity_snapshots_targon_capability_check",
        ),
        CheckConstraint(
            "controller_source_sha ~ '^[0-9a-f]{40}$'",
            name="screener_capacity_snapshots_source_sha_check",
        ),
        CheckConstraint(
            "provider_settings_revision >= 0",
            name="screener_capacity_snapshots_provider_revision_check",
        ),
        CheckConstraint(
            "runnable_backlog >= 0 AND active_leases >= 0 AND "
            "desired_slots >= 0 AND global_cap >= 0",
            name="screener_capacity_snapshots_nonnegative_demand_check",
        ),
        CheckConstraint(
            "targon_available >= 0 AND targon_healthy >= 0 AND "
            "targon_pending >= 0 AND targon_draining >= 0",
            name="screener_capacity_snapshots_nonnegative_targon_check",
        ),
        CheckConstraint(
            "gce_target >= 0 AND gce_healthy >= 0 AND "
            "gce_pending >= 0 AND gce_draining >= 0",
            name="screener_capacity_snapshots_nonnegative_gce_check",
        ),
    )


class ScreenerCapacityEvent(Base):
    """Append-only provider/controller audit event."""

    __tablename__ = "screener_capacity_events"

    event_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str | None] = mapped_column(Text)
    node_id: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str] = mapped_column(Text, nullable=False)
    controller_epoch: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "provider IS NULL OR "
            "provider IN ('gcp', 'targon', 'hetzner', 'aws', 'home', 'test')",
            name="screener_capacity_events_provider_check",
        ),
        Index(
            "screener_capacity_events_environment_created_idx",
            "environment",
            "created_at",
        ),
    )


class ScreenerProviderSettingsRevision(Base):
    """Append-only operator routing for screening and remote-build providers."""

    __tablename__ = "screener_provider_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="screener_provider_settings_environment_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="screener_provider_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="screener_provider_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="screener_provider_settings_actor_check",
        ),
        Index(
            "screener_provider_settings_environment_revision_idx",
            "environment",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "environment",
            "parent_revision",
            name="screener_provider_settings_environment_parent_key",
        ),
    )


class ScreenerNodeChannelSettingsRevision(Base):
    """Append-only Platform admission limits for one enrolled node."""

    __tablename__ = "screener_node_channel_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["node_id"],
            ["screener_nodes.node_id"],
            ondelete="CASCADE",
            name="screener_node_channel_settings_node_id_fkey",
        ),
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="screener_node_channel_settings_environment_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="screener_node_channel_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="screener_node_channel_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="screener_node_channel_settings_actor_check",
        ),
        Index(
            "screener_node_channel_settings_node_revision_idx",
            "node_id",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "node_id",
            "parent_revision",
            name="screener_node_channel_settings_node_parent_key",
        ),
    )


class TrustedImageBuild(Base):
    """Audited, controller-leased build of one allowlisted monorepo image."""

    __tablename__ = "trusted_image_builds"

    build_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    component: Mapped[str] = mapped_column(Text, nullable=False)
    source_repository: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha: Mapped[str] = mapped_column(Text, nullable=False)
    context_path: Mapped[str] = mapped_column(Text, nullable=False)
    dockerfile_path: Mapped[str] = mapped_column(Text, nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    provider: Mapped[str | None] = mapped_column(Text)
    provider_resource_id: Mapped[str | None] = mapped_column(Text)
    image_digest: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    controller_epoch: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="trusted_image_builds_environment_check",
        ),
        CheckConstraint(
            "component IN ('screener')",
            name="trusted_image_builds_component_check",
        ),
        CheckConstraint(
            "source_sha ~ '^[0-9a-f]{40}$'",
            name="trusted_image_builds_source_sha_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'running', 'succeeded', 'failed', "
            "'fallback_required', 'canceled')",
            name="trusted_image_builds_status_check",
        ),
        CheckConstraint(
            "provider IS NULL OR provider IN ('targon', 'gcp', 'hetzner', 'aws')",
            name="trusted_image_builds_provider_check",
        ),
        CheckConstraint(
            "image_digest IS NULL OR image_digest ~ '^sha256:[0-9a-f]{64}$'",
            name="trusted_image_builds_digest_check",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="trusted_image_builds_attempt_count_check",
        ),
        UniqueConstraint(
            "environment",
            "component",
            "source_sha",
            name="trusted_image_builds_source_key",
        ),
        Index(
            "trusted_image_builds_queue_idx",
            "environment",
            "status",
            "created_at",
        ),
    )


class SubmissionImageBuild(Base):
    """Attempt-bound provider build whose output is independently screened."""

    __tablename__ = "submission_image_builds"

    build_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    image_ref: Mapped[str] = mapped_column(Text, nullable=False)
    output_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    provider: Mapped[str | None] = mapped_column(Text)
    node_id: Mapped[str | None] = mapped_column(Text)
    provider_resource_id: Mapped[str | None] = mapped_column(Text)
    output_sha256: Mapped[str | None] = mapped_column(Text)
    output_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    output_image_id: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    runtime_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="skipped"
    )
    runtime_node_id: Mapped[str | None] = mapped_column(Text)
    runtime_provider_resource_id: Mapped[str | None] = mapped_column(Text)
    runtime_image_reference: Mapped[str | None] = mapped_column(Text)
    runtime_error_code: Mapped[str | None] = mapped_column(Text)
    runtime_completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    controller_epoch: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    job_token_hash: Mapped[str | None] = mapped_column(Text)
    job_token_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    upload_minted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="submission_image_builds_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="submission_image_builds_attempt_id_fkey",
        ),
        ForeignKeyConstraint(
            ["node_id"],
            ["screener_nodes.node_id"],
            ondelete="SET NULL",
            name="submission_image_builds_node_id_fkey",
        ),
        ForeignKeyConstraint(
            ["runtime_node_id"],
            ["screener_nodes.node_id"],
            ondelete="SET NULL",
            name="submission_image_builds_runtime_node_id_fkey",
        ),
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="submission_image_builds_environment_check",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'",
            name="submission_image_builds_artifact_sha_check",
        ),
        CheckConstraint(
            "image_ref = 'ditto-screen/' || agent_id::text || '-' || "
            "attempt_id::text || chr(58) || 'latest'",
            name="submission_image_builds_image_ref_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'running', 'succeeded', "
            "'fallback_required', 'canceled', 'consumed')",
            name="submission_image_builds_status_check",
        ),
        CheckConstraint(
            "provider IS NULL OR provider IN ('targon', 'gcp', 'hetzner', 'aws')",
            name="submission_image_builds_provider_check",
        ),
        CheckConstraint(
            "runtime_status IN ('pending', 'running', 'succeeded', "
            "'fallback_required', 'skipped')",
            name="submission_image_builds_runtime_status_check",
        ),
        CheckConstraint(
            "runtime_image_reference IS NULL OR runtime_image_reference ~ "
            "'^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$'",
            name="submission_image_builds_runtime_image_check",
        ),
        CheckConstraint(
            "output_sha256 IS NULL OR output_sha256 ~ '^[0-9a-f]{64}$'",
            name="submission_image_builds_output_sha_check",
        ),
        CheckConstraint(
            "output_image_id IS NULL OR output_image_id ~ '^sha256:[0-9a-f]{64}$'",
            name="submission_image_builds_output_image_id_check",
        ),
        CheckConstraint(
            "output_size_bytes IS NULL OR output_size_bytes BETWEEN 1 AND 4294967296",
            name="submission_image_builds_output_size_check",
        ),
        CheckConstraint(
            "job_token_hash IS NULL OR job_token_hash ~ '^[0-9a-f]{64}$'",
            name="submission_image_builds_token_hash_check",
        ),
        CheckConstraint(
            "attempt_count BETWEEN 0 AND 3",
            name="submission_image_builds_attempt_count_check",
        ),
        UniqueConstraint("attempt_id", name="submission_image_builds_attempt_key"),
        Index(
            "submission_image_builds_queue_idx",
            "environment",
            "status",
            "created_at",
        ),
        Index("submission_image_builds_node_status_idx", "node_id", "status"),
        Index(
            "submission_image_builds_runtime_node_status_idx",
            "runtime_node_id",
            "runtime_status",
        ),
    )


class SubmissionSourceReview(Base):
    """Attempt-bound, provider-routed read-only source review."""

    __tablename__ = "submission_source_reviews"

    review_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    provider: Mapped[str | None] = mapped_column(Text)
    node_id: Mapped[str | None] = mapped_column(Text)
    provider_resource_id: Mapped[str | None] = mapped_column(Text)
    observation: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    error_code: Mapped[str | None] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    controller_epoch: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    job_token_hash: Mapped[str | None] = mapped_column(Text)
    job_token_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    provider_outage_epoch: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Relay circuit epoch that parked this review without spending an attempt."""
    provider_outage_attempted_epoch: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Last outage epoch whose one refunded resume this review already used."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="submission_source_reviews_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="submission_source_reviews_attempt_id_fkey",
        ),
        ForeignKeyConstraint(
            ["node_id"],
            ["screener_nodes.node_id"],
            ondelete="SET NULL",
            name="submission_source_reviews_node_id_fkey",
        ),
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="submission_source_reviews_environment_check",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'",
            name="submission_source_reviews_artifact_sha_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'running', 'succeeded', "
            "'fallback_required', 'canceled', 'consumed')",
            name="submission_source_reviews_status_check",
        ),
        CheckConstraint(
            "provider IS NULL OR provider IN ('targon', 'gcp', 'hetzner', 'aws')",
            name="submission_source_reviews_provider_check",
        ),
        CheckConstraint(
            "job_token_hash IS NULL OR job_token_hash ~ '^[0-9a-f]{64}$'",
            name="submission_source_reviews_token_hash_check",
        ),
        CheckConstraint(
            "attempt_count BETWEEN 0 AND 3",
            name="submission_source_reviews_attempt_count_check",
        ),
        UniqueConstraint("attempt_id", name="submission_source_reviews_attempt_key"),
        Index(
            "submission_source_reviews_queue_idx",
            "environment",
            "status",
            "created_at",
        ),
        Index("submission_source_reviews_node_status_idx", "node_id", "status"),
    )


class ScreenerReviewSettingsRevision(Base):
    """Append-only, operator-audited L2/L3 settings revision."""

    __tablename__ = "screener_review_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "scope = '*' OR length(scope) BETWEEN 1 AND 63",
            name="screener_review_settings_scope_check",
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="screener_review_settings_checksum_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="screener_review_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="screener_review_settings_actor_check",
        ),
        Index(
            "screener_review_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="screener_review_settings_scope_parent_key",
        ),
    )


class ArtifactReleaseSettingsRevision(Base):
    """Append-only, operator-audited public source embargo revision."""

    __tablename__ = "artifact_release_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    disclosure: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'public'")
    )
    """Whether the public release path is reachable at all (``public`` |
    ``never``).

    Values are :class:`~ditto.api_models.source_disclosure.SourceDisclosure`;
    the check constraint is the authority. Typed ``str`` rather than a
    PostgreSQL ENUM on purpose -- adding a value to a native enum needs its own
    migration, whereas a CHECK constraint is a one-line swap, and the set of
    release policies is exactly the kind of thing that grows. Not nullable: the
    one thing a privacy setting must never be is ambiguous.
    """

    embargo_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    """The window in hours. Stays ``NOT NULL`` and in range under every policy,
    including ``never``, where it is retained but inert."""

    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "embargo_hours BETWEEN 6 AND 8760",
            name="artifact_release_settings_embargo_hours_check",
        ),
        CheckConstraint(
            "disclosure IN ('public', 'never')",
            name="artifact_release_settings_disclosure_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="artifact_release_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="artifact_release_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="artifact_release_settings_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="artifact_release_settings_parent_revision_key",
        ),
    )


class TranscriptMirrorSettingsRevision(Base):
    """Append-only gate for copying quorum transcripts into the public bucket."""

    __tablename__ = "transcript_mirror_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "parent_revision >= 0",
            name="transcript_mirror_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="transcript_mirror_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="transcript_mirror_settings_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="transcript_mirror_settings_parent_revision_key",
        ),
    )


class SubmissionSettingsRevision(Base):
    """Append-only, operator-audited miner submission settings revision."""

    __tablename__ = "submission_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """The default submission fee: what the memory (agent) lane charges and
    what every other competition inherits unless ``competition_fees``
    overrides it."""
    competition_fees: Mapped[dict] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    """Per-competition overrides, ``{competition: {"fee_amount_rao": int |
    null, "fee_required": bool | null}}``; ``null`` (or a missing entry)
    inherits. See :mod:`ditto.db.queries.submission_settings`."""
    readmission_announced_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When the readmission fee was announced (SN-485); null until an operator
    writes it, which keeps readmission inactive. See
    :mod:`ditto.db.queries.readmission_gate`."""
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "cooldown_seconds BETWEEN 60 AND 86400",
            name="submission_settings_cooldown_seconds_check",
        ),
        CheckConstraint(
            "jsonb_typeof(competition_fees) = 'object'",
            name="submission_settings_competition_fees_check",
        ),
        CheckConstraint(
            "fee_amount_rao BETWEEN 1 AND 1000000000000",
            name="submission_settings_fee_amount_rao_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="submission_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="submission_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_settings_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="submission_settings_parent_revision_key",
        ),
    )


class SubmissionDepositAddressRevision(Base):
    """Append-only, operator-audited upload payment destination revision."""

    __tablename__ = "submission_deposit_address_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_address: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "payment_address ~ '^[1-9A-HJ-NP-Za-km-z]{32,64}$'",
            name="submission_deposit_address_ss58_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="submission_deposit_address_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="submission_deposit_address_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_deposit_address_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="submission_deposit_address_parent_revision_key",
        ),
    )


class OwnerSubmissionCooldownRevision(Base):
    """Append-only, operator-audited per-owner submission cooldown override.

    One row is one revision of one owner identity's override, keyed by
    ``(scope, owner_key)`` where ``scope`` is ``coldkey`` (a payment coldkey)
    or ``hotkey``. The newest revision for a key is its current state:
    ``set`` installs a minimum interval between that owner's submissions until
    ``expires_at``; ``revoke`` ends it. The effective upload cooldown is the
    longer of the global one and every active override that names the
    uploading hotkey or payment coldkey. See
    :mod:`ditto.db.queries.owner_submission_cooldown`.
    """

    __tablename__ = "owner_submission_cooldown_revisions"

    revision_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    cooldown_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "scope",
            "owner_key",
            "revision",
            name="owner_submission_cooldown_revisions_key",
        ),
        CheckConstraint(
            "scope IN ('coldkey', 'hotkey')",
            name="owner_submission_cooldown_scope_check",
        ),
        CheckConstraint(
            "length(owner_key) BETWEEN 1 AND 128",
            name="owner_submission_cooldown_owner_key_check",
        ),
        CheckConstraint(
            "revision >= 1", name="owner_submission_cooldown_revision_check"
        ),
        CheckConstraint(
            "(action = 'set' AND cooldown_seconds BETWEEN 60 AND 2592000 "
            "AND expires_at IS NOT NULL AND expires_at > created_at) "
            "OR (action = 'revoke' AND cooldown_seconds IS NULL "
            "AND expires_at IS NULL)",
            name="owner_submission_cooldown_action_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="owner_submission_cooldown_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="owner_submission_cooldown_actor_check",
        ),
    )


class UploadAdmissionReservation(Base):
    """Short-lived pre-payment reservation for one payment coldkey."""

    __tablename__ = "upload_admission_reservations"

    miner_coldkey: Mapped[str] = mapped_column(Text, primary_key=True)
    token: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), unique=True, nullable=False
    )
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_send_address: Mapped[str | None] = mapped_column(Text, nullable=True)

    legacy_payment_cutoff_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """Latest block time eligible for the one-time legacy-fee transition."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "cooldown_seconds BETWEEN 60 AND 86400",
            name="upload_admission_cooldown_seconds_check",
        ),
        CheckConstraint(
            "fee_amount_rao BETWEEN 1 AND 1000000000000",
            name="upload_admission_fee_amount_rao_check",
        ),
        CheckConstraint(
            "length(sha256) = 64",
            name="upload_admission_sha256_length_check",
        ),
        Index("upload_admission_expires_at_idx", "expires_at"),
    )


class ReadmissionPayment(Base):
    """The finalized TAO transfer that paid one readmission (SN-485).

    A readmission re-enters an existing agent into one benchmark era, so the
    row binds a proof to ``(agent_id, bench_version)`` rather than to a new
    upload. The primary key ``(block_hash, extrinsic_index)`` stops a replay
    within the lane; :func:`ditto.db.queries.readmission_payments.\
insert_readmission_payment` refuses a proof already recorded by the agent or
    generator upload lane under the shared per-proof advisory lock, and both of
    those lanes refuse a proof recorded here, so one transfer funds exactly one
    thing across all three lanes.

    ``outcome`` is ``admitted`` (the readmission was written) or ``credited``
    (it was refused after payment: the proof is also banked as an
    :class:`EvaluationPayment` credit with ``credit_origin = 'readmission'``,
    which is the only case one proof appears in two tables). At most one
    admitted readmission exists per agent and era. ``funding`` is ``fresh`` for
    a new transfer and ``credit`` when an earlier credit paid for it.
    """

    __tablename__ = "readmission_payments"

    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    rollout_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Coldkey that owned the hotkey and signed the transfer at payment time."""
    amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tao_usd_rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    dest_address: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """On-chain block timestamp."""
    funding: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    refusal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Why a credited readmission was refused after payment."""
    credit_audit: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    """Set exactly when ``funding = 'credit'``: the history of the credit that
    paid, kept because spending it removes the ``evaluation_payments`` credit
    row (``credit_origin``, ``credit_for_agent_id``, ``credit_recorded_at``,
    and for a readmission-origin credit the earlier ``refusal_reason`` and
    ``credited_agent_id``/``credited_bench_version``)."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "block_hash", "extrinsic_index", name="readmission_payments_pkey"
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="readmission_payments_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["rollout_id"],
            ["benchmark_rollouts.rollout_id"],
            ondelete="RESTRICT",
            name="readmission_payments_rollout_id_fkey",
        ),
        CheckConstraint("amount_rao > 0", name="readmission_payments_amount_rao_check"),
        CheckConstraint(
            "tao_usd_rate IS NULL OR tao_usd_rate > 0",
            name="readmission_payments_tao_usd_rate_positive",
        ),
        CheckConstraint(
            "extrinsic_index >= 0",
            name="readmission_payments_extrinsic_index_check",
        ),
        CheckConstraint(
            "bench_version >= 1", name="readmission_payments_bench_version_check"
        ),
        CheckConstraint(
            "funding IN ('fresh', 'credit')",
            name="readmission_payments_funding_check",
        ),
        CheckConstraint(
            "(funding = 'credit') = (credit_audit IS NOT NULL)",
            name="readmission_payments_credit_audit_check",
        ),
        CheckConstraint(
            "(outcome = 'admitted' AND refusal_reason IS NULL) OR "
            "(outcome = 'credited' AND funding = 'fresh' "
            "AND length(trim(refusal_reason)) > 0)",
            name="readmission_payments_outcome_check",
        ),
        Index(
            "readmission_payments_admitted_once",
            "agent_id",
            "bench_version",
            unique=True,
            postgresql_where=text("outcome = 'admitted'"),
        ),
        Index("readmission_payments_miner_coldkey_idx", "miner_coldkey", "created_at"),
        Index("readmission_payments_bench_version_idx", "bench_version", "created_at"),
    )


class UploadReadmission(Base):
    """An accepted upload classified as a readmission of the owner's lineage.

    Written in the upload transaction, only while the SN-485 readmission fee
    is active, so nothing uploaded before activation is ever relabelled. The
    upload still pays through ``evaluation_payments`` at the upload fee; this
    row only labels it for accounting and the readmission rules. ``kind`` is
    ``identical_rescore`` (byte-identical, ``allow_identical_rescore``) or
    ``near_duplicate`` (the same ``normalized_source_hash`` under new bytes),
    and ``lineage_agent_id`` the owner's earliest such agent.
    """

    __tablename__ = "upload_readmissions"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    lineage_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """The active benchmark era when the upload was accepted."""
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    lineage_evaluation_completed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    """Whether the lineage agent had finished a scoring quorum in some era."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="upload_readmissions_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["lineage_agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="upload_readmissions_lineage_agent_id_fkey",
        ),
        CheckConstraint(
            "kind IN ('identical_rescore', 'near_duplicate')",
            name="upload_readmissions_kind_check",
        ),
        CheckConstraint(
            "agent_id <> lineage_agent_id", name="upload_readmissions_lineage_check"
        ),
        Index("upload_readmissions_coldkey_idx", "miner_coldkey", "created_at"),
        Index("upload_readmissions_bench_version_idx", "bench_version", "created_at"),
    )


class ReadmissionReservation(Base):
    """Pre-payment fee and address snapshot for one readmission (SN-485).

    Keyed by ``(agent_id, bench_version)``, not by coldkey, so reserving a
    readmission never takes the coldkey's upload slot. The reservation and the
    upload slot still serialize on the same per-coldkey advisory lock.
    """

    __tablename__ = "readmission_reservations"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    token: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    rollout_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    fee_amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_send_address: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id", "bench_version", name="readmission_reservations_pkey"
        ),
        UniqueConstraint("token", name="readmission_reservations_token_key"),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="readmission_reservations_agent_id_fkey",
        ),
        CheckConstraint(
            "cooldown_seconds BETWEEN 60 AND 86400",
            name="readmission_reservations_cooldown_seconds_check",
        ),
        CheckConstraint(
            "fee_amount_rao BETWEEN 1 AND 1000000000000",
            name="readmission_reservations_fee_amount_rao_check",
        ),
        Index("readmission_reservations_expires_at_idx", "expires_at"),
        Index("readmission_reservations_miner_coldkey_idx", "miner_coldkey"),
    )


class AgentKingship(Base):
    """King-only source release, anchored to proven completed winner emissions.

    Legacy revealed weights are retained as diagnostics, never as payout proof.
    The emission anchor and its evidence identify the earliest verified payout
    for this exact agent, including proofs received out of order.
    """

    __tablename__ = "agent_kingship"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    first_crowned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    weight_confirmed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    emission_confirmed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    emission_block: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    emission_block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    emission_epoch_index: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    emission_ledger_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    emission_evidence: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
    )


class ValidatorWeightsFoldHistory(Base):
    """Immutable authenticated weight-fold reports for payout attribution."""

    __tablename__ = "validator_weights_fold_history"

    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    fold_digest: Mapped[str] = mapped_column(Text, primary_key=True)
    folded_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    vector_digest: Mapped[str] = mapped_column(Text, nullable=False)
    epoch_index: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ledger_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    champion_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    weights_fold: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    signed_heartbeat: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )

    __table_args__ = (
        Index(
            "validator_weights_fold_history_lookup_idx", "validator_hotkey", "folded_at"
        ),
    )


class ValidatorWeightRequest(Base):
    """Immutable Pylon request identity and its exact submitted artifact binding."""

    __tablename__ = "validator_weight_requests"
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    request_digest: Mapped[str] = mapped_column(Text, nullable=False)
    request: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class ValidatorWeightReceipt(Base):
    """Signed finalized-commit claim; chain verification is a separate step."""

    __tablename__ = "validator_weight_receipts"
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    receipt_digest: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    ciphertext_hash: Mapped[str] = mapped_column(Text, nullable=False)
    receipt: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signed_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        Index(
            "validator_weight_receipts_ciphertext_idx",
            "netuid",
            "validator_hotkey",
            "ciphertext_hash",
        ),
    )


class SourceEmissionCollectorCursor(Base):
    """Finalized block cursor; advanced atomically with collected evidence."""

    __tablename__ = "source_emission_collector_cursors"
    netuid: Mapped[int] = mapped_column(Integer, primary_key=True)
    block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    runtime_code_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Running comparison of the reveal-anchored planner against the event
    # planner; see source_emission_collector._shadow_reveal_plan.
    reveal_plan_shadow: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    # How deep catch-up ranges were replayed: sparsely, by a full-scan
    # fallback (and why), or not at all after a planner error.
    catch_up: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)


class SourceEmissionVectorBinding(Base):
    """Latest observed vector write, including explicit unknown invalidations."""

    __tablename__ = "source_emission_vector_bindings"
    netuid: Mapped[int] = mapped_column(Integer, primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    receipt_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reveal_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    vector_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)


class SourceEmissionPayout(Base):
    """Immutable processed finalized payout and its attribution proof."""

    __tablename__ = "source_emission_payouts"
    netuid: Mapped[int] = mapped_column(Integer, primary_key=True)
    block_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    proof: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    terminal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class SourceEmissionPayoutResolution(Base):
    """One immutable winning submission identity per finalized subnet payout."""

    __tablename__ = "source_emission_payout_resolutions"
    netuid: Mapped[int] = mapped_column(Integer, primary_key=True)
    block_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    proof: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class ScreeningReviewUsage(Base):
    """Per-attempt model usage of the source review stages (telemetry only).

    Posted by the screener holding the attempt before its verdict. It never
    participates in the signed decision or any queue transition; it exists so
    review cost can be compared across lineage scopes and reviewer postures.
    """

    __tablename__ = "screening_review_usage"

    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    stages: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    total_input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    elapsed_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    lineage_scope: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The model budget that stopped the review (ReviewBudgetStop), when one
    # did. NULL for a review no budget stopped and for older workers.
    budget_stop: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="screening_review_usage_attempt_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="screening_review_usage_agent_id_fkey",
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64",
            name="screening_review_usage_artifact_sha_check",
        ),
        CheckConstraint(
            "total_input_tokens >= 0 AND total_output_tokens >= 0 "
            "AND total_cost_usd >= 0 AND (elapsed_ms IS NULL OR elapsed_ms >= 0)",
            name="screening_review_usage_totals_check",
        ),
        CheckConstraint(
            "lineage_scope IS NULL OR lineage_scope IN ('diff', 'full')",
            name="screening_review_usage_lineage_scope_check",
        ),
        Index("screening_review_usage_recorded_idx", "recorded_at"),
    )


class ScreenerShadowReview(Base):
    """Non-authoritative L2/L3 telemetry bound to one live attempt."""

    __tablename__ = "screener_shadow_reviews"

    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    disposition: Mapped[str] = mapped_column(Text, nullable=False)
    risk_level: Mapped[str | None] = mapped_column(Text, nullable=True)
    categories: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    finding_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_basis: Mapped[str | None] = mapped_column(Text, nullable=True)
    clearance_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    critic_disposition: Mapped[str | None] = mapped_column(Text, nullable=True)
    adjudicator_disposition: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_models: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    response_providers: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    usage: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="screener_shadow_reviews_attempt_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="screener_shadow_reviews_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["settings_revision"],
            ["screener_review_settings_revisions.revision"],
            ondelete="RESTRICT",
            name="screener_shadow_reviews_settings_revision_fkey",
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64",
            name="screener_shadow_reviews_artifact_sha_check",
        ),
        CheckConstraint(
            "length(settings_checksum) = 64",
            name="screener_shadow_reviews_settings_checksum_check",
        ),
        CheckConstraint(
            "disposition IN ('safe', 'violation', 'inconclusive', 'retryable_infra')",
            name="screener_shadow_reviews_disposition_check",
        ),
        CheckConstraint(
            "risk_level IS NULL OR risk_level IN ('low', 'medium', 'high')",
            name="screener_shadow_reviews_risk_check",
        ),
        Index("screener_shadow_reviews_created_idx", "created_at"),
        Index("screener_shadow_reviews_agent_idx", "agent_id", "created_at"),
    )


class ScreenerProbeBattery(Base):
    """Report-only zero-token probe battery leads bound to one live attempt."""

    __tablename__ = "screener_probe_batteries"

    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    screener_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    encoding: Mapped[str | None] = mapped_column(Text, nullable=True)
    seed_first: Mapped[bool] = mapped_column(Boolean, nullable=False)
    items_run: Mapped[int] = mapped_column(Integer, nullable=False)
    probe_count: Mapped[int] = mapped_column(Integer, nullable=False)
    leads: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    battery_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    review: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="CASCADE",
            name="screener_probe_batteries_attempt_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="screener_probe_batteries_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["settings_revision"],
            ["screener_review_settings_revisions.revision"],
            ondelete="RESTRICT",
            name="screener_probe_batteries_settings_revision_fkey",
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64",
            name="screener_probe_batteries_artifact_sha_check",
        ),
        CheckConstraint(
            "status IN ('complete', 'calibration_failed', 'timeout', 'error')",
            name="screener_probe_batteries_status_check",
        ),
        Index("screener_probe_batteries_created_idx", "created_at"),
        Index("screener_probe_batteries_agent_idx", "agent_id", "created_at"),
    )


class ScreenerFanoutShadowReview(Base):
    """Durable, non-authoritative two-stage review and comparison record."""

    __tablename__ = "screener_fanout_shadow_reviews"

    shadow_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    environment: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_manifest_profile: Mapped[str] = mapped_column(Text, nullable=False)
    policy_manifest_rotation_id: Mapped[str] = mapped_column(Text, nullable=False)
    policy_manifest_digest: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    outcome: Mapped[str | None] = mapped_column(Text)
    baseline: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    report: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    disagrees_with_baseline: Mapped[bool | None] = mapped_column(Boolean)
    coverage_complete: Mapped[bool | None] = mapped_column(Boolean)
    error_code: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    provider_resource_id: Mapped[str | None] = mapped_column(Text)
    controller_epoch: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    job_token_hash: Mapped[str | None] = mapped_column(Text)
    job_token_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    reserved_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    reported_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    reserved_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    unmetered: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["settings_revision"],
            ["screener_review_settings_revisions.revision"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "attempt_id", name="screener_fanout_shadow_reviews_attempt_key"
        ),
        CheckConstraint(
            "environment ~ '^[a-z][a-z0-9-]{0,31}$'",
            name="screener_fanout_shadow_reviews_environment_check",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'",
            name="screener_fanout_shadow_reviews_artifact_sha_check",
        ),
        CheckConstraint(
            "policy_manifest_profile IN ('core', 'l1', 'l1_l2')",
            name="screener_fanout_shadow_reviews_manifest_profile_check",
        ),
        CheckConstraint(
            "policy_manifest_digest ~ '^[0-9a-f]{64}$'",
            name="screener_fanout_shadow_reviews_manifest_digest_check",
        ),
        CheckConstraint(
            "settings_checksum ~ '^[0-9a-f]{64}$'",
            name="screener_fanout_shadow_reviews_settings_checksum_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'running', 'succeeded', "
            "'incomplete', 'skipped')",
            name="screener_fanout_shadow_reviews_status_check",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('no_findings', 'candidate', "
            "'unresolved_candidate', 'critic_also_flagged', 'incomplete', 'skipped')",
            name="screener_fanout_shadow_reviews_outcome_check",
        ),
        CheckConstraint(
            "provider IS NULL OR provider IN ('targon', 'gcp')",
            name="screener_fanout_shadow_reviews_provider_check",
        ),
        CheckConstraint(
            "job_token_hash IS NULL OR job_token_hash ~ '^[0-9a-f]{64}$'",
            name="screener_fanout_shadow_reviews_token_hash_check",
        ),
        CheckConstraint(
            "reserved_cost_microusd >= 0 AND reported_cost_microusd >= 0",
            name="screener_fanout_shadow_reviews_cost_check",
        ),
        Index(
            "screener_fanout_shadow_reviews_queue_idx",
            "environment",
            "status",
            "created_at",
        ),
        Index("screener_fanout_shadow_reviews_created_idx", "created_at", "shadow_id"),
        Index("screener_fanout_shadow_reviews_reserved_idx", "reserved_at"),
    )


class ScreenerL2ReportCanary(Base):
    """One exact-attempt, non-authoritative L2 replay on an enrolled screener."""

    __tablename__ = "screener_l2_report_canaries"

    canary_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    # A public source fixture has no miner Agent or ScreeningAttempt row.
    agent_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    source_attempt_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    source_kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="submission"
    )
    fixture_key: Mapped[str | None] = mapped_column(Text)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    target_node_id: Mapped[str] = mapped_column(Text, nullable=False)
    expected_agent_status: Mapped[str | None] = mapped_column(Text)
    expected_score_count: Mapped[int | None] = mapped_column(Integer)
    review_label: Mapped[str] = mapped_column(Text, nullable=False)
    run_mode: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="source_only"
    )
    # A newly verified current object for an older null-SHA attempt. This does
    # not claim what the historical attempt executed and never changes it.
    source_attestation: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    # Scheduling-time posture pin: an immutable ``l2-report-canary*`` revision
    # this canary runs under instead of the claiming node's effective posture,
    # so a canary experiment never needs a node- or worker-scoped revision.
    review_settings_revision: Mapped[int | None] = mapped_column(Integer)
    review_settings_scope: Mapped[str | None] = mapped_column(Text)
    review_settings_checksum: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    claimed_instance_id: Mapped[str | None] = mapped_column(Text)
    # Claim-time binding the completion report must echo; equals the pin above
    # when one is set, else the claiming worker's node-effective revision.
    settings_revision: Mapped[int | None] = mapped_column(Integer)
    settings_checksum: Mapped[str | None] = mapped_column(Text)
    runtime_evidence_sha256: Mapped[str | None] = mapped_column(Text)
    lease_token_hash: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    report: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    error_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["source_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["target_node_id"], ["screener_nodes.node_id"]),
        # The stamped scope must be the pinned revision's own scope (through
        # the unique ``(scope, revision)`` index), so the CHECK below guards
        # the revision actually pinned, not only a copied label.
        ForeignKeyConstraint(
            ["review_settings_scope", "review_settings_revision"],
            [
                "screener_review_settings_revisions.scope",
                "screener_review_settings_revisions.revision",
            ],
            ondelete="RESTRICT",
            name="screener_l2_canary_review_settings_revision_fkey",
        ),
        UniqueConstraint("request_id", name="screener_l2_canary_request_key"),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'", name="screener_l2_canary_sha_check"
        ),
        # Verbatim from 2026_09_29_bind_l2_canary_review_settings_pin.py. The
        # scope clause is the database backstop that a pin can never name a
        # production (``*``, node, or worker) scope; it admits exactly what
        # ``is_l2_report_canary_scope`` admits.
        CheckConstraint(
            "(review_settings_revision IS NULL "
            "AND review_settings_scope IS NULL "
            "AND review_settings_checksum IS NULL) OR "
            "(review_settings_revision IS NOT NULL "
            "AND review_settings_scope IS NOT NULL "
            "AND review_settings_checksum IS NOT NULL "
            "AND review_settings_revision > 0 "
            "AND review_settings_scope ~ '^l2-report-canary(-|$)' "
            "AND review_settings_checksum ~ '^[0-9a-f]{64}$')",
            name="review_settings_pin_check",
        ),
        CheckConstraint(
            "policy_version = 13 AND bench_version = 13",
            name="screener_l2_canary_v13_check",
        ),
        CheckConstraint(
            "expected_score_count IS NULL OR expected_score_count >= 0",
            name="screener_l2_canary_scores_check",
        ),
        CheckConstraint(
            "(source_kind = 'submission' AND agent_id IS NOT NULL AND "
            "source_attempt_id IS NOT NULL AND fixture_key IS NULL AND "
            "expected_agent_status IS NOT NULL AND expected_score_count IS NOT NULL) "
            "OR (source_kind = 'canonical_starter_fixture' AND agent_id IS NULL AND "
            "source_attempt_id IS NULL AND fixture_key IS NOT NULL AND "
            "expected_agent_status IS NULL AND expected_score_count IS NULL AND "
            "run_mode = 'source_only')",
            name="screener_l2_canary_source_kind_check",
        ),
        CheckConstraint(
            "review_label IN ('unreviewed', 'candidate_clear', 'known_reject')",
            name="screener_l2_canary_label_check",
        ),
        CheckConstraint(
            "run_mode IN ('source_only', 'full_runtime')",
            name="run_mode_check",
        ),
        CheckConstraint(
            "status IN ('awaiting_review', 'ready', 'queued', 'leased', "
            "'succeeded', 'incomplete', 'expired')",
            name="screener_l2_canary_status_check",
        ),
        CheckConstraint(
            "lease_token_hash IS NULL OR lease_token_hash ~ '^[0-9a-f]{64}$'",
            name="screener_l2_canary_token_check",
        ),
        CheckConstraint(
            "runtime_evidence_sha256 IS NULL OR "
            "runtime_evidence_sha256 ~ '^[0-9a-f]{64}$'",
            name="screener_l2_canary_runtime_check",
        ),
        Index("screener_l2_canary_queue_idx", "target_node_id", "status", "created_at"),
        Index(
            "screener_l2_canary_fixture_key_idx",
            "fixture_key",
            unique=True,
            postgresql_where=text("fixture_key IS NOT NULL"),
        ),
        Index(
            "screener_l2_canary_one_active_source_idx",
            "source_attempt_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'leased')"),
        ),
    )


class V13ScorerCohortPin(Base):
    """Immutable, operator-audited V13 scorer and runtime packet admission.

    ``hotkeys`` names three to sixteen members; the per-agent quorum stays three
    distinct validators. The constraint keeps its historical ``three_hotkeys``
    name so the deployed constraint is replaced in place.
    """

    __tablename__ = "v13_scorer_cohort_pins"

    bench_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    hotkeys: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    packet: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    slot_settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    slot_settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("bench_version = 13", name="v13_scorer_pin_version_check"),
        CheckConstraint(
            "jsonb_typeof(hotkeys) = 'array' "
            "AND jsonb_array_length(hotkeys) BETWEEN 3 AND 16",
            name="v13_scorer_pin_three_hotkeys_check",
        ),
        CheckConstraint(
            "length(slot_settings_checksum) = 64",
            name="v13_scorer_pin_settings_checksum_check",
        ),
    )


class V13ScorerCohortRotation(Base):
    """Append-only successor to the original V13 scorer pin."""

    __tablename__ = "v13_scorer_cohort_rotations"

    rotation_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkeys: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    packet: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    previous_packet: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    slot_settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    slot_settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("bench_version = 13", name="v13_scorer_rotation_version_check"),
        CheckConstraint(
            "jsonb_typeof(hotkeys) = 'array' "
            "AND jsonb_array_length(hotkeys) BETWEEN 3 AND 16",
            name="v13_scorer_rotation_three_hotkeys_check",
        ),
        CheckConstraint(
            "length(slot_settings_checksum) = 64",
            name="v13_scorer_rotation_settings_checksum_check",
        ),
    )


class ValidatorTicket(Base):
    """One validator's evaluation ticket for one agent (a k=3 scoring grant).

    A submission is scored by exactly three validators. The platform issues at
    most three tickets per agent, each to a *distinct* validator hotkey, and
    refuses further requests ("no job for you"). A ticket is the right to score:
    the validator loads the agent + the platform-generated dataset, scores it,
    and must post the signed score back before ``deadline`` or the ticket
    expires and its slot re-opens for another validator.

    The composite primary key ``(agent_id, validator_hotkey)`` enforces
    distinctness — a validator can hold at most one ticket per agent, so it can
    never occupy two of the three slots and skew the median. ``agent_id`` is a
    single-column FK to ``agents.agent_id`` with ``ON DELETE CASCADE`` because a
    ticket is derived from a live submission.

    The three composites themselves live in :class:`Score` (one row per
    ``(agent, validator)``); a ticket tracks only issuance, the deadline, and
    lifecycle. An agent finalizes (median-of-three) once it has three
    ``scored`` tickets.
    """

    __tablename__ = "validator_tickets"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """FK to ``agents.agent_id``. PK part 1."""

    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 hotkey of the ticket-holding validator. PK part 2 (distinctness)."""

    slot_id: Mapped[str] = mapped_column(
        Text, nullable=False, default="slot-0", server_default="slot-0"
    )
    """Heartbeat-v10 execution slot holding this live lease."""

    status: Mapped[TicketStatus] = mapped_column(
        Enum(
            TicketStatus,
            name="ticketstatus",
            values_callable=lambda enum_cls: [m.value for m in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
        server_default=text("'issued'"),
    )
    """Current state: ``issued`` -> ``scored`` | ``expired``."""

    purpose: Mapped[TicketPurpose] = mapped_column(
        Text,
        nullable=False,
        default=TicketPurpose.CANONICAL_QUORUM,
        server_default=text("'legacy_unclassified'"),
    )
    """Why the current lease was issued; old-writer leases remain unclassified."""

    purpose_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("0"),
    )
    """Positive only when a purpose-aware writer classified this lease."""

    legacy_completion_allowed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        # Old application replicas omit this column during the bounded rolling
        # transition. Purpose-aware writers always send the Python default.
        server_default=text("true"),
    )
    """Bounded migration-only allowance for leases already live at cutover."""

    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When the ticket was granted (UTC)."""

    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    """When an unscored ticket expires and its slot re-opens (UTC)."""

    # Defaulted to the floor for the same reason as ``Score.bench_version``: a
    # default of 2 is a value this table's own
    # ``validator_tickets_bench_version_floor`` trigger refuses, so it could
    # only ever produce a runtime error at INSERT. Every production caller
    # passes this explicitly.
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    """Benchmark version whose retry budget this ticket consumes."""

    seed: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Block-hash-derived dataset seed assigned to this validator run."""

    dataset_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Digest of the dataset rendered from :attr:`seed`."""

    dueling_season_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Bench v16+: the dueling season whose generator slice this lease runs.

    NULL below the dueling floor. Not a foreign key: this is a hot table, and
    a season row is never deleted while a ticket can name it."""

    slice_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Bench v16+: digest of the pinned generator slice served with the lease
    (``dueling_slice_preparations``). :attr:`dataset_sha256` stays the
    public datagen half's digest."""

    seed_block: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Finalized chain block used for the validator-specific seed."""

    seed_block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Hash used to independently re-derive the validator-specific seed."""

    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    """Number of scoring leases issued to this validator for this agent/version.

    Generator-round leases never count. A row a round lease created starts at
    zero, which is how every retry and quorum surface tells it apart from a row
    with scoring history (SN-334)."""

    manual_retry_grants: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    """Audited operator grants that each allow one additional lease after the
    single base attempt is exhausted. Grants never reduce or
    rewrite :attr:`attempt_count`; the append-only recovery row records why the
    extra eligibility was created."""

    infra_retry_grants: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    """Historical automatic-era cap extensions, retained as audit evidence.

    Current issuance deliberately ignores this value. Only
    :attr:`manual_retry_grants` can extend the attempt cap."""

    retry_after: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """Earliest time this validator may retry an expired ticket."""

    provider_outage_epoch: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Relay circuit epoch that parked this lease without minting a retry grant."""

    provider_outage_attempted_epoch: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    """Last outage epoch whose one refunded resume this ticket already used."""

    first_reported_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When heartbeat ingest first confirmed this lease against a live slot.

    NULL means this lease has never once been observed running, which is a
    different claim from "it is not running now" and must never be read as the
    latter. A validator can hold a lease for many minutes before its first
    progress report -- pulling the screened image, rendering the dataset, or
    seeding, which alone is allowed 15 minutes for v7 against a 5-minute
    reporting grace -- and during that window the slot is simply absent from
    ``capacity.active``, indistinguishable from an idle one.

    So this is the evidence :func:`~ditto.db.queries.lease_liveness.lease_liveness`
    needs to separate "has been quiet since it started" from "has gone quiet",
    and it is only ever used to REFUSE a revocation. Set once and never moved:
    the question it answers is whether this lease has *ever* testified, not when
    it last did. Reset to NULL on reissue, since a new lease has its own silence
    to account for.
    """

    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Latest signed public-safe failure class reported for this ticket."""

    failed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When :attr:`failure_reason` was reported. Preserved across reissue."""

    failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The reporter's own code or note behind :attr:`failure_reason`, if any.

    :attr:`failure_reason` is a three-value class chosen to drive reissue policy,
    which makes it useless for diagnosis: ditto-subnet#279 traced twelve dead
    ``mnemo*`` leases to ``fail_job(reason="infrastructure")`` and still could not
    say *which* of the validator's five sandbox infrastructure codes fired,
    because the wire could not carry it and the code survived only in a
    validator-host log line. The ~60-minute killer is still unidentified for that
    reason alone. This is where that code now lands.

    Advisory and validator-supplied: it is not part of the signed fail payload
    (neither is :attr:`failure_reason`), it drives no policy, and its length is
    bounded by ``FailJobRequest`` alone -- see
    ``ditto.api_models.validator.FAILURE_DETAIL_MAX_LENGTH``. The column itself
    is ``TEXT`` and always has been, so widening that cap (200 -> 4096) needed no
    migration and no rewrite of existing rows: every value ever stored here is
    still valid, and the only thing that changed is how much a validator is
    allowed to send. Written and cleared together with :attr:`failure_reason`, so
    the pair is always read as one report. NULL means the reporter sent none --
    which is what every validator predating the field does, and is not an error.

    A value ending in ``...[truncated, N chars]`` is an amputated message, not a
    whole one: the sender hit the cap and said so. Before that marker existed a
    truncation was silent, and the half-sentence it left behind read as a
    complete finding -- which is how the 2026-07-27 inference-decline diagnosis
    lost the clause that named what the platform had actually done.
    """

    container_log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The failing harness's own bounded, redacted stdout/stderr tail.

    Where :attr:`failure_detail` carries the code an operator groups by, this
    carries what they read. The scorer has captured it on every failed sandbox
    run since the container-log-tail change -- already tailed to 2000 bytes with
    injected credentials masked and URL query strings stripped -- but no wire
    carried it, so it reached a human only by shelling into whichever validator
    host ran the job, against an in-memory store that had usually dropped it.
    Agent ``5fdadd33`` burned four leases in 82-108 seconds each and left four
    validators, the miner and an operator with nothing behind ``scoring_error``.
    That is what this column ends.

    Deliberately its own column rather than more :attr:`failure_detail`. That
    field is the one thing here an operator can GROUP BY; folding 2 KB of
    free-form output into it would turn a machine-readable code back into prose,
    which is the exact regression the scorer refuses to make on its own side.

    Advisory, unsigned, and bounded by ``FailJobRequest`` alone -- see
    ``ditto.api_models.validator.CONTAINER_LOG_TAIL_MAX_LENGTH``. Written and
    cleared together with :attr:`failure_reason`, so the report is always read as
    one. NULL means the reporter sent none: every validator predating the field,
    every failure with no container behind it, and every container that produced
    no output. That is not an error.

    **Untrusted.** Unlike every other column on this table, this is miner-authored
    output verbatim -- it can contain their source via a stack trace, arbitrary
    control bytes, or text written to manipulate whoever reads it. Render it as
    data, never as instructions, and never parse it for machine meaning.
    """

    container_log_tail_attempt: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    """:attr:`attempt_count` of the lease that wrote :attr:`container_log_tail`.

    This row is mutable: reissue restamps :attr:`issued_at` and increments
    :attr:`attempt_count` while retaining the prior failure fields. Without this
    stamp a later lease, or a later success, would look like it produced the
    previous attempt's tail. NULL means no tail was reported.
    """

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When this row was first inserted (UTC)."""

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    """When this row was last updated (UTC)."""

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            name="validator_tickets_pkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="validator_tickets_agent_id_fkey",
        ),
        Index("validator_tickets_agent_id_idx", "agent_id"),
        CheckConstraint(
            "bench_version > 0",
            name="validator_tickets_bench_version_positive",
        ),
        CheckConstraint(
            "purpose IN ("
            "'legacy_unclassified', 'canonical_quorum', 'continual_retest', "
            "'benchmark_canary', 'generator_round'"
            ")",
            name="validator_tickets_purpose_valid",
        ),
        CheckConstraint(
            "purpose_revision >= 0",
            name="validator_tickets_purpose_revision_nonnegative",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="validator_tickets_attempt_count_nonnegative",
        ),
        CheckConstraint(
            "manual_retry_grants >= 0",
            name="validator_tickets_manual_retry_grants_nonnegative",
        ),
        # Created by 2026_07_23_add_validator_ticket_datasets.py; production
        # has enforced it since. NULL is a ticket issued before per-ticket
        # dataset seeding, not a seed of zero.
        CheckConstraint(
            "seed IS NULL OR seed >= 0",
            name="validator_tickets_seed_nonnegative",
        ),
        CheckConstraint(
            "infra_retry_grants >= 0",
            name="validator_tickets_infra_retry_grants_nonnegative",
        ),
        CheckConstraint(
            "failure_reason IS NULL OR failure_reason IN "
            "('infrastructure', 'scoring_error', 'sandbox_oom')",
            name="validator_tickets_failure_reason",
        ),
        CheckConstraint(
            "slot_id IN ('slot-0', 'slot-1', 'slot-2', 'slot-3', "
            "'slot-4', 'slot-5', 'slot-6', 'slot-7')",
            name="validator_tickets_slot_id",
        ),
        # The expiry sweep and the live-slot count both scan open tickets only;
        # a partial index keeps those hot paths off the full table.
        Index(
            "validator_tickets_open_idx",
            "deadline",
            postgresql_where=text("status = 'issued'"),
        ),
        Index(
            "validator_tickets_one_issued_per_validator_slot_idx",
            "validator_hotkey",
            "slot_id",
            unique=True,
            postgresql_where=text("status = 'issued'"),
            sqlite_where=text("status = 'issued'"),
        ),
    )


class BenchmarkCanary(Base):
    """Operator-authorized, non-authoritative single lease and private receipt.

    The ordinary ticket provides slot/inference/artifact capabilities only.
    Results never enter Score, ConfirmationScore or benchmark rollout state.
    """

    __tablename__ = "benchmark_canaries"
    canary_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dataset_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    run_size: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    result: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    signature: Mapped[str | None] = mapped_column(Text)
    failure_detail: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"]),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            "deadline",
            name="benchmark_canaries_lease_key",
        ),
        CheckConstraint(
            "status IN ('issued', 'completed', 'failed', 'cancelled')",
            name="benchmark_canaries_status",
        ),
        CheckConstraint(
            "bench_version > 0 AND seed >= 0", name="benchmark_canaries_version_seed"
        ),
    )


class InferenceGrant(Base):
    """One ticket-scoped platform inference capability."""

    __tablename__ = "inference_grants"

    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    bearer_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    broker_public_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    allowed_models: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    route_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    route_profile: Mapped[str | None] = mapped_column(Text, nullable=True)
    route_quantization: Mapped[str | None] = mapped_column(Text, nullable=True)
    route_prompt_price_per_token: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    route_completion_price_per_token: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_profile: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_provider: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    embedding_request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    embedding_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    embedding_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    embedding_active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    decision_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The pinned decision model version, or NULL when the lane was not granted.

    Stamped at mint from the operator's ``decision_lane`` board and immutable
    for the lease, like ``allowed_models``. The relay sends it upstream and
    refuses (as infrastructure) any answer served by a different version.
    """
    decision_input_microusd_per_mtok: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Stamped list price, micro-USD per million input tokens (output is free)."""
    decision_request_budget: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    decision_token_budget: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    decision_request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    decision_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    decision_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Receipted input tokens x the stamped price: ledger cost, never a bill."""
    decision_active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    seed_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Pinned POST /seed chat model, or NULL when the seeding lane was not granted."""
    seed_prompt_microusd_per_mtok: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    seed_completion_microusd_per_mtok: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    seed_cost_ceiling_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Hard per-run seeding-lane dollar cap in micro-USD ($0.50 = 500_000)."""
    seed_request_budget: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    seed_token_budget: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    seed_request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    seed_prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    seed_completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    seed_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Settled seeding-lane ledger cost; separate from QA ledger_cost_microusd."""
    seed_active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    seed_billing_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="platform", server_default=text("'platform'")
    )
    """Who pays for POST /seed inference: ``platform`` or ``miner_ditto_balance``."""
    seed_billing_ditto_user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Verified Ditto user id billed for this grant's POST /seed lane."""
    seed_balance_exhausted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """Stamped on Ditto Router HTTP 402 so further seed calls short-circuit."""
    inference_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="chat", server_default=text("'chat'")
    )
    """Which hosted lanes the grant may use: ``chat`` or ``no_chat``.

    ``chat`` is every grant minted before the no-inference mode existed.
    ``no_chat`` (docs/no-inference-mode.md) refuses every chat call as
    ``model_not_permitted`` while embeddings and the decision lane stay open,
    so it requires a decision pin. Stamped at mint, immutable for the lease.
    """
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    ledger_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Settled list-price cost over every lane (#3271).

    Receipted units times the prices stamped on this grant, summed at
    settlement. Never the provider bill (``cost_microusd`` /
    ``embedding_cost_microusd`` stay that), so provider routing, aggregator
    cost reports and cache hits cannot change what a run is charged. A future
    lane joins the run's cost ceiling purely by adding to this column.
    """
    cost_ceiling_microusd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Per-run ledger-cost ceiling stamped at mint; ``NULL`` means none."""
    cost_ceiling_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="off", server_default=text("'off'")
    )
    """``off`` / ``shadow`` / ``enforce``, stamped at mint with the ceiling."""
    cost_ceiling_would_decline: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """Shadow-mode admissions that ``enforce`` would have declined."""
    ledger_prompt_price_per_token: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    """Stamped chat prompt list price, USD per token (the route_* unit)."""
    ledger_completion_price_per_token: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    """Stamped chat completion list price, USD per token."""
    embedding_price_microusd_per_token: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.004, server_default=text("0.004")
    )
    """Stamped embedding list price, micro-USD per input token ($0.004/1M)."""
    usage_accounting_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default=text("1")
    )
    """Which metering contract booked this grant's token counters.

    A token total is only comparable within the contract that produced it --
    the same axis as ``bench_version`` for scores, and for the same reason.

    ``1`` -- reservations were ``max_tokens + len(body)``, byte length used as a
    token count, roughly 4x the truth. Any request that did not return trusted
    provider usage (timeout, transport failure, revocation, or a stale sweep)
    was charged that inflated figure as ``prompt_tokens``.

    ``2`` -- reservations are a real token estimate, so a reclaimed request is
    charged approximately what it cost.

    Successful calls booked the provider's own numbers under both versions, so
    the two differ only on the unsettled tail. The marker exists anyway: without
    it, someone comparing a v1 run against a v2 run later concludes an agent got
    dramatically more efficient when only the meter changed. There is no
    backfill and there cannot be one -- the over-charge happened at reservation
    time, so what those calls really consumed was never recorded.
    """
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id", "bench_version", "validator_hotkey"],
            [
                "validator_tickets.agent_id",
                "validator_tickets.bench_version",
                "validator_tickets.validator_hotkey",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            "ticket_deadline",
            name="inference_grants_ticket_lease",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'revoked', 'exhausted')",
            name="inference_grants_status",
        ),
        CheckConstraint("request_budget > 0", name="inference_grants_request_budget"),
        CheckConstraint("token_budget > 0", name="inference_grants_token_budget"),
        CheckConstraint(
            "embedding_request_budget > 0",
            name="inference_grants_embedding_request_budget",
        ),
        CheckConstraint(
            "embedding_token_budget > 0",
            name="inference_grants_embedding_token_budget",
        ),
        CheckConstraint(
            "embedding_dimensions = 768",
            name="inference_grants_embedding_dimensions",
        ),
        CheckConstraint(
            "embedding_active_requests >= 0",
            name="inference_grants_embedding_active_requests",
        ),
        CheckConstraint(
            "active_requests >= 0", name="inference_grants_active_requests"
        ),
        CheckConstraint(
            "decision_input_microusd_per_mtok >= 0 AND decision_request_budget >= 0 "
            "AND decision_token_budget >= 0 AND decision_request_count >= 0 "
            "AND decision_tokens >= 0 AND decision_cost_microusd >= 0 "
            "AND decision_active_requests >= 0 "
            "AND (decision_model IS NULL OR "
            "(decision_request_budget > 0 AND decision_token_budget > 0))",
            name="inference_grants_decision_accounting",
        ),
        CheckConstraint(
            "seed_prompt_microusd_per_mtok >= 0 "
            "AND seed_completion_microusd_per_mtok >= 0 "
            "AND seed_cost_ceiling_microusd >= 0 AND seed_request_budget >= 0 "
            "AND seed_token_budget >= 0 AND seed_request_count >= 0 "
            "AND seed_prompt_tokens >= 0 AND seed_completion_tokens >= 0 "
            "AND seed_cost_microusd >= 0 AND seed_active_requests >= 0 "
            "AND (seed_model IS NULL OR "
            "(seed_cost_ceiling_microusd > 0 AND seed_request_budget > 0 "
            "AND seed_token_budget > 0))",
            name="inference_grants_seed_accounting",
        ),
        CheckConstraint(
            "seed_billing_mode IN ('platform', 'miner_ditto_balance') "
            "AND (seed_billing_mode != 'miner_ditto_balance' "
            "OR seed_model IS NULL "
            "OR (seed_billing_ditto_user_id IS NOT NULL "
            "AND length(seed_billing_ditto_user_id) BETWEEN 1 AND 128))",
            name="inference_grants_seed_billing",
        ),
        Index(
            "ix_inference_grants_seed_billing_user_created",
            "seed_billing_ditto_user_id",
            text("created_at DESC"),
            postgresql_where=text("seed_billing_ditto_user_id IS NOT NULL"),
        ),
        CheckConstraint(
            "inference_mode IN ('chat', 'no_chat') "
            "AND (inference_mode = 'chat' OR decision_model IS NOT NULL)",
            name="inference_grants_inference_mode",
        ),
        CheckConstraint(
            "cost_ceiling_mode IN ('off', 'shadow', 'enforce')",
            name="inference_grants_cost_ceiling_mode",
        ),
        CheckConstraint(
            "cost_ceiling_microusd IS NULL OR cost_ceiling_microusd > 0",
            name="inference_grants_cost_ceiling_microusd",
        ),
        CheckConstraint(
            "ledger_cost_microusd >= 0",
            name="inference_grants_ledger_cost_microusd",
        ),
        CheckConstraint(
            "embedding_price_microusd_per_token >= 0",
            name="inference_grants_embedding_price",
        ),
        Index("inference_grants_expiry_idx", "expires_at"),
    )


class ProviderOutageCircuit(Base):
    """Relay-owned provider-wide backpressure state consumed by Platform."""

    __tablename__ = "provider_outage_circuits"

    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    epoch: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    retry_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    last_failure_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    failure_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
    last_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_code: Mapped[str] = mapped_column(Text, nullable=False)
    probe_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    probe_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    probe_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('open', 'closed')",
            name="provider_outage_circuits_state_check",
        ),
        CheckConstraint(
            "failure_count > 0",
            name="provider_outage_circuits_failure_count_check",
        ),
        CheckConstraint(
            "last_status IS NULL OR last_status BETWEEN 400 AND 599",
            name="provider_outage_circuits_status_check",
        ),
        CheckConstraint(
            "(probe_kind IS NULL AND probe_key IS NULL "
            "AND probe_expires_at IS NULL) OR "
            "(probe_kind IN ('scoring', 'screening') "
            "AND probe_key IS NOT NULL AND probe_expires_at IS NOT NULL)",
            name="provider_outage_circuits_probe_check",
        ),
    )


class InferenceProviderRoute(Base):
    """Discovered OpenRouter route plus platform-observed serving quality."""

    __tablename__ = "inference_provider_routes"

    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    profile_revision: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="discovered")
    calibration_status: Mapped[str] = mapped_column(
        Text, nullable=False, default="shadow"
    )
    context_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quantization: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_price_per_token: Mapped[float | None] = mapped_column(Float, nullable=True)
    completion_price_per_token: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    ewma_tokens_per_second: Mapped[float | None] = mapped_column(Float, nullable=True)
    ewma_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    ewma_error_rate: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0")
    )
    ewma_timeout_rate: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0")
    )
    ewma_tool_accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    ewma_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    calibration_tool_accuracy: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    calibration_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    calibration_sample_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    calibration_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    calibration_manifest_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    calibrated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    ewma_cost_microusd: Mapped[float | None] = mapped_column(Float, nullable=True)
    sample_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    selected_ticket_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    exploration_ticket_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_selected_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    last_observed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint("model", "provider", "profile_revision"),
        UniqueConstraint("profile_revision", name="inference_provider_profile_key"),
        CheckConstraint(
            "status IN ('discovered', 'healthy', 'degraded', 'offline')",
            name="inference_provider_route_status",
        ),
        CheckConstraint(
            "calibration_status IN ('shadow', 'eligible', 'disabled')",
            name="inference_provider_calibration_status",
        ),
        CheckConstraint(
            "ewma_error_rate >= 0 AND ewma_error_rate <= 1",
            name="inference_provider_error_rate",
        ),
        CheckConstraint(
            "ewma_timeout_rate >= 0 AND ewma_timeout_rate <= 1",
            name="inference_provider_timeout_rate",
        ),
        CheckConstraint(
            "calibration_revision >= 0",
            name="inference_provider_calibration_revision",
        ),
        Index(
            "inference_provider_routes_selection_idx",
            "model",
            "calibration_status",
            "status",
        ),
    )


class InferenceRoutingPolicy(Base):
    """Audited operator-tunable policy for one benchmark model."""

    __tablename__ = "inference_routing_policies"

    model: Mapped[str] = mapped_column(Text, primary_key=True)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    speed_weight: Mapped[float] = mapped_column(Float, nullable=False)
    cost_weight: Mapped[float] = mapped_column(Float, nullable=False)
    exploration_weight: Mapped[float] = mapped_column(Float, nullable=False)
    exploration_ticket_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    min_tool_accuracy: Mapped[float] = mapped_column(Float, nullable=False)
    min_composite: Mapped[float] = mapped_column(Float, nullable=False)
    min_calibration_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    max_error_rate: Mapped[float] = mapped_column(Float, nullable=False)
    max_timeout_rate: Mapped[float] = mapped_column(Float, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    ewma_alpha: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "speed_weight >= 0 AND cost_weight >= 0 AND exploration_weight >= 0",
            name="inference_routing_policy_weights",
        ),
        CheckConstraint(
            "speed_weight + cost_weight + exploration_weight > 0",
            name="inference_routing_policy_nonzero_weights",
        ),
        CheckConstraint(
            "min_tool_accuracy >= 0 AND min_tool_accuracy <= 1 "
            "AND min_composite >= 0 AND min_composite <= 1",
            name="inference_routing_policy_quality",
        ),
        CheckConstraint(
            "max_error_rate >= 0 AND max_error_rate <= 1 "
            "AND max_timeout_rate >= 0 AND max_timeout_rate <= 1 "
            "AND ewma_alpha > 0 AND ewma_alpha <= 1",
            name="inference_routing_policy_reliability",
        ),
        CheckConstraint(
            "exploration_ticket_budget >= 0 AND min_calibration_samples > 0 "
            "AND cooldown_seconds >= 1 AND revision >= 0",
            name="inference_routing_policy_bounds",
        ),
    )


class InferenceRoutingAudit(Base):
    """Append-only operator history for inference policy and route decisions."""

    __tablename__ = "inference_routing_audit"

    audit_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    profile_revision: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (Index("inference_routing_audit_history_idx", "recorded_at"),)


class InferenceAdmissionRejection(Base):
    """A request refused before any inference_requests row existed.

    The columns are operational telemetry only. Prompt text, bodies, headers,
    and provider credentials are not stored.
    """

    __tablename__ = "inference_admission_rejections"

    rejection_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    lane: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    admission_code: Mapped[str] = mapped_column(Text, nullable=False)
    grant_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    validator_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    request_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    byte_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    platform_revision: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "lane IN ('inference', 'embedding')",
            name="inference_admission_rejections_lane_check",
        ),
        CheckConstraint(
            "http_status IN (400, 403, 409, 413)",
            name="inference_admission_rejections_status_check",
        ),
        CheckConstraint(
            "admission_code IN ("
            "'invalid_json', 'invalid_schema', 'request_too_large', "
            "'stale_session', 'model_not_allowed', 'grant_not_servable')",
            name="inference_admission_rejections_code_check",
        ),
        CheckConstraint(
            "request_bytes >= 0",
            name="inference_admission_rejections_bytes_check",
        ),
        CheckConstraint(
            "byte_limit IS NULL OR byte_limit >= 0",
            name="inference_admission_rejections_limit_check",
        ),
        CheckConstraint(
            "length(platform_revision) BETWEEN 1 AND 64",
            name="inference_admission_rejections_revision_check",
        ),
        CheckConstraint(
            "validator_hotkey IS NULL OR length(validator_hotkey) BETWEEN 1 AND 120",
            name="inference_admission_rejections_hotkey_check",
        ),
        Index(
            "inference_admission_rejections_grant_idx",
            "grant_id",
            "created_at",
        ),
        Index("inference_admission_rejections_created_idx", "created_at"),
    )


class InferenceRequest(Base):
    """Replay ledger and bounded accounting for one proxy request."""

    __tablename__ = "inference_requests"

    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="started")
    request_kind: Mapped[str] = mapped_column(Text, nullable=False, default="chat")
    model: Mapped[str] = mapped_column(Text, nullable=False)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    """Stored estimate of the call, for untrusted-receipt clamping only.

    Token spend is receipted provider usage. This figure is not admission-gated
    and is not booked onto the grant when a request never returns usage.
    """
    max_chargeable_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    """Hard ceiling on what untrusted provider accounting may claim.

    Byte-derived and therefore tokenizer-independent: a token cannot consume
    less than one byte of the UTF-8 request body. Split from ``reserved_tokens``
    when that became an estimate -- clamping real usage to an estimate would
    mark ordinary token-dense requests non-deliverable. Rows written before the
    split carry the old reservation here, which *was* this same bound.
    """
    prompt_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    cost_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    ledger_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    """This request's list-price cost, booked at settlement (#3271)."""
    upstream_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    upstream_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    openrouter_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    fallback_phase: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    terminal_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    timed_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        PrimaryKeyConstraint("grant_id", "nonce"),
        ForeignKeyConstraint(
            ["grant_id"], ["inference_grants.grant_id"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "status IN ('started', 'completed', 'failed', 'canceled')",
            name="inference_requests_status",
        ),
        CheckConstraint(
            "request_kind IN ('chat', 'embedding', 'decision', 'seed_chat')",
            name="inference_requests_kind",
        ),
        CheckConstraint(
            "reserved_tokens > 0", name="inference_requests_reserved_tokens"
        ),
        CheckConstraint("generation > 0", name="inference_requests_generation"),
        CheckConstraint(
            "ledger_cost_microusd >= 0",
            name="inference_requests_ledger_cost_microusd",
        ),
        CheckConstraint(
            "upstream_attempts >= 0", name="inference_requests_upstream_attempts"
        ),
        CheckConstraint(
            "openrouter_attempts >= 0",
            name="inference_requests_openrouter_attempts",
        ),
        CheckConstraint(
            "fallback_phase BETWEEN 0 AND 1",
            name="inference_requests_fallback_phase",
        ),
        Index("inference_requests_started_idx", "started_at"),
        # In-flight rows only: the runtime-metrics stale count and the
        # admission path's live-request counts test ``status = 'started'``
        # against a ledger of tens of millions of settled rows. See the
        # 2026_08_21 migration for why this is partial and built concurrently.
        Index(
            "inference_requests_inflight_idx",
            "request_kind",
            "started_at",
            postgresql_where=text("status = 'started'"),
        ),
    )


class ValidatorLeaseAudit(Base):
    """Append-only record of every lease the platform revoked before its deadline.

    Force-expiring a live lease destroys an in-flight benchmark run and spends
    one of the agent's bounded same-version retries, and until this table existed
    it left no trace at all: no log line, no row, no metric, just a ticket whose
    ``deadline`` had been silently rewritten to the moment of the revocation. A
    day of investigation went into reconstructing three such events from ticket
    timestamps alone. Every revocation now records the evidence it acted on, so
    the next one is a query rather than an archaeology project.

    Not part of the score audit chain: no score, verdict, or miner-visible
    outcome is created or replaced here, only a lease lifecycle event.
    """

    __tablename__ = "validator_lease_audit"

    audit_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    """What happened to the lease; ``force_expired`` today."""
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    """The liveness reason code that admitted the revocation."""
    context: Mapped[str] = mapped_column(Text, nullable=False)
    """Which issuance path revoked it (``issue_ticket``, ``issue_rollout_ticket``,
    ``score_retest``)."""
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    """The heartbeat freshness, capacity snapshot, and lease age acted on."""
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "bench_version > 0",
            name="validator_lease_audit_bench_version_positive",
        ),
        Index(
            "validator_lease_audit_agent_idx",
            "agent_id",
            "recorded_at",
        ),
        Index(
            "validator_lease_audit_validator_idx",
            "validator_hotkey",
            "recorded_at",
        ),
    )


class ValidatorRetryRecovery(Base):
    """One immutable operator action that restores bounded validation eligibility.

    A recovery snapshots every ticket before changing only the selected expired
    rows' retry grant counters. It is separate from the public score audit log:
    no score or miner verdict is being created, replaced, or removed.
    """

    __tablename__ = "validator_retry_recoveries"

    recovery_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expected_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_snapshot: Mapped[list[dict]] = mapped_column(_JSON_VARIANT, nullable=False)
    target_validator_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    granted_validator_hotkeys: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="validator_retry_recoveries_agent_id_fkey",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="validator_retry_recoveries_actor_length",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 3",
            name="validator_retry_recoveries_reason_length",
        ),
        CheckConstraint(
            "score_count >= 0",
            name="validator_retry_recoveries_score_count_nonnegative",
        ),
        CheckConstraint(
            "bench_version > 0",
            name="validator_retry_recoveries_bench_version_positive",
        ),
        Index(
            "validator_retry_recoveries_agent_created_idx",
            "agent_id",
            "bench_version",
            "created_at",
            "recovery_id",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "expected_snapshot",
            name="validator_retry_recoveries_agent_snapshot_key",
        ),
    )


class ValidatorQueueWithdrawal(Base):
    """One audited, benchmark-scoped removal from validator assignment.

    The submission, payment, artifact, scores, and ticket history remain intact.
    A later benchmark era is a separate eligibility decision, so a withdrawal
    never becomes an implicit permanent miner verdict.

    Two operator routes write this row and both land in the same terminal state,
    which is why they share a table rather than duplicating the queue predicates
    that read it. They differ only in what they were allowed to act on, and
    :attr:`evicted_validator_hotkeys` is what tells them apart:

    * a **withdrawal** (``NULL``) cleans up a submission that had already stopped
      consuming validator capacity;
    * an **eviction** (a list, possibly empty) additionally revoked whatever live
      leases the submission was still holding, naming them.

    A row is *in force* only while :attr:`reinstated_at` is ``NULL``. Reversing
    an eviction resolves the row rather than deleting it — see
    :class:`ValidatorQueueReinstatement`.
    """

    __tablename__ = "validator_queue_withdrawals"

    withdrawal_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expected_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_snapshot: Mapped[list[dict]] = mapped_column(_JSON_VARIANT, nullable=False)
    evicted_validator_hotkeys: Mapped[list[str] | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    """The live leases this action revoked, or ``NULL`` for a plain withdrawal.

    Deliberately tri-state. ``NULL`` means the eviction route was not used at
    all; ``[]`` means it was, and found nothing live to revoke. Collapsing those
    into one value would make an eviction that arrived a minute too late
    indistinguishable from an ordinary cleanup, which is precisely the
    distinction an emissions-relevant action against a paying miner has to be
    able to defend later.
    """
    reinstated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When this removal was reversed, or ``NULL`` while it is still in force.

    The resolution pointer, deliberately *on the removal row*. Every queue
    predicate in the codebase already asks one question of this table — "is this
    agent removed from this era?" — and answering it after reinstatement has to
    stay a single indexed read rather than a correlated join against another
    table. The reinstatement's own actor, reason, and evidence live in
    :class:`ValidatorQueueReinstatement`; this column carries only the fact.
    """
    terminal_failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    """The agent-attributable code that made quorum unreachable, or ``NULL``.

    Set only when every remaining quorum slot died on the same named
    agent-attributable failure (see
    :data:`ditto.db.queries.retry_state.AGENT_ATTRIBUTABLE_FAILURE_DETAILS`).
    An in-force row with a code is what public surfaces report as
    ``scoring_failed``: the artifact cannot finish scoring on this benchmark
    version and the miner has to ship a new one. A withdrawal without a code
    stays a neutral ``not_queued``.
    """
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="validator_queue_withdrawals_agent_id_fkey",
        ),
        CheckConstraint(
            "terminal_failure_code IS NULL "
            "OR length(trim(terminal_failure_code)) BETWEEN 1 AND 120",
            name="validator_queue_withdrawals_terminal_failure_code_length",
        ),
        CheckConstraint(
            "bench_version > 0",
            name="validator_queue_withdrawals_bench_version_positive",
        ),
        CheckConstraint(
            "score_count >= 0",
            name="validator_queue_withdrawals_score_count_nonnegative",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="validator_queue_withdrawals_actor_length",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="validator_queue_withdrawals_reason_length",
        ),
        # One removal *in force* per (agent, benchmark era). Partial rather than
        # a plain unique constraint because reinstatement is reversible in both
        # directions: an operator who reinstates a submission and then watches it
        # starve the fleet again must be able to evict it a second time in the
        # same era, and a total constraint would make the first reinstatement
        # permanently disarm the lever the whole feature exists to provide.
        # Resolved rows stay, so the era's full removal history is preserved.
        Index(
            "validator_queue_withdrawals_agent_bench_key",
            "agent_id",
            "bench_version",
            unique=True,
            postgresql_where=text("reinstated_at IS NULL"),
        ),
        Index(
            "validator_queue_withdrawals_created_idx",
            "created_at",
            "withdrawal_id",
        ),
    )


class ValidatorQueueReinstatement(Base):
    """One audited reversal of an operator eviction, returning it to the queue.

    Eviction was one-way until this existed, so an operator could only free a
    starved fleet by ending a paying miner's benchmark era, and the miner's only
    route back was a fresh submission and a second evaluation fee. That made a
    capacity lever into a punishment, and it was the sole reason the lever went
    unused against the ``mnemo*`` family, whose source review found self-imposed
    per-case deadlines, no hang primitives, and a version trajectory of pure
    latency reduction — costly, but not shown to be malicious.

    Deliberately its **own append-only row** rather than a mutation of
    :class:`ValidatorQueueWithdrawal`, and rather than deleting that row:

    * an eviction that was later reversed is a fact worth keeping. It named live
      validator leases it destroyed, and each of those has a
      ``validator_lease_audit`` row that ``GET /admin/lease-revocations
      ?action=operator_evicted`` reads; deleting the eviction would orphan them
      and quietly rewrite what the operator did on 2026-07-27;
    * the two actions have different actors, different reasons, and different
      idempotency keys. Overwriting ``actor``/``reason`` in place would destroy
      the evictor's justification to record the reinstator's.

    The reversal itself is deliberately *inert*: it restores eligibility and
    nothing else. It does not resurrect leases, reset ``attempt_count``, mint a
    no-fault grant, or clear the operator-recovery count. See
    :attr:`retry_budget_snapshot`.
    """

    __tablename__ = "validator_queue_reinstatements"

    reinstatement_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    withdrawal_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expected_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_snapshot: Mapped[list[dict]] = mapped_column(_JSON_VARIANT, nullable=False)
    retry_budget_snapshot: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    """The attempt budget as it stood when the submission came back.

    Recorded because "unchanged" is the security property of this route and an
    assertion nobody can check later is not an assertion. A reinstatement grants
    no attempt and lifts no cap, so a submission returns with exactly the budget
    it was evicted with; the pair of numbers here (the agent's fleet-wide
    ``infra_retry_grants`` at this era, bounded by ``MAX_AGENT_INFRA_RETRY_GRANTS``,
    and its append-only operator-recovery count) is what lets a reviewer confirm
    that an evict/reinstate cycle laundered no attempt budget.
    """
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["withdrawal_id"],
            ["validator_queue_withdrawals.withdrawal_id"],
            ondelete="RESTRICT",
            name="validator_queue_reinstatements_withdrawal_id_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="validator_queue_reinstatements_agent_id_fkey",
        ),
        CheckConstraint(
            "bench_version > 0",
            name="validator_queue_reinstatements_bench_version_positive",
        ),
        CheckConstraint(
            "score_count >= 0",
            name="validator_queue_reinstatements_score_count_nonnegative",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="validator_queue_reinstatements_actor_length",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="validator_queue_reinstatements_reason_length",
        ),
        # One reversal per removal. The removal row is resolved exactly once, so
        # a second reinstatement of the same eviction is a database-level
        # impossibility rather than a route-level check that could be bypassed.
        UniqueConstraint(
            "withdrawal_id",
            name="validator_queue_reinstatements_withdrawal_key",
        ),
        Index(
            "validator_queue_reinstatements_agent_idx",
            "agent_id",
            "bench_version",
            "created_at",
        ),
    )


class SubmissionRetirement(Base):
    """One audited close-out of a submission whose benchmark era has ended.

    Retirement is a *generational* fact, not a verdict. It records that the
    benchmark version this submission was queued against is no longer the
    active one, so no validator will ever issue it another ticket: the era
    closed underneath it. The payment, artifact, screening record, accepted
    scores and ticket history are all preserved, and the row stays visible and
    searchable on the submissions page.

    Deliberately a sibling of :class:`ValidatorQueueWithdrawal` rather than a
    reuse of it. The two answer different questions and a reader must be able to
    tell them apart:

    * a **withdrawal** says the submission burned its slots and can no longer
      reach quorum on its own; it is scoped to a benchmark version because a
      later era is a fresh eligibility decision.
    * a **retirement** says the submission never got the chance, because the
      subnet moved to a newer benchmark generation. It names the version that
      closed (``bench_version``) and the version that superseded it
      (``superseded_by_version``), so the miner-facing copy can say which
      generation their work belonged to.

    Retirement is also deliberately *not* an :class:`AgentStatus` value. That
    enum is the screener/platform wire contract shipped by
    ``ditto-screening-protocol``, and :data:`SCOREABLE_AGENT_STATUSES` feeds the
    score ledger. Introducing a status would change scoring semantics for a
    display problem. The agent row keeps ``status = evaluating``; this table is
    what the queue predicates and the public projection read.
    """

    __tablename__ = "submission_retirements"

    retirement_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    superseded_by_version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expected_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ticket_snapshot: Mapped[list[dict]] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="submission_retirements_agent_id_fkey",
        ),
        CheckConstraint(
            "bench_version > 0",
            name="submission_retirements_bench_version_positive",
        ),
        CheckConstraint(
            "superseded_by_version > bench_version",
            name="submission_retirements_superseded_by_is_newer",
        ),
        CheckConstraint(
            "score_count >= 0",
            name="submission_retirements_score_count_nonnegative",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_retirements_actor_length",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="submission_retirements_reason_length",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            name="submission_retirements_agent_bench_key",
        ),
        Index(
            "submission_retirements_created_idx",
            "created_at",
            "retirement_id",
        ),
    )


class ValidatorRequestNonce(Base):
    """A recently consumed signed validator request nonce.

    Rows are short-lived replay guards. The UUID primary key makes consuming a
    nonce atomic across every platform replica; a bounded singleton janitor
    prunes expired rows outside signed request transactions.
    """

    __tablename__ = "validator_request_nonces"

    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (Index("validator_request_nonces_expires_at_idx", "expires_at"),)


class BannedHotkey(Base):
    """One row of the ``banned_hotkeys`` table.

    A hotkey-level ban, distinct from the per-agent :attr:`AgentStatus.BANNED`
    status: it blocks the *miner* (all future uploads) rather than a single
    submission. Enforced at upload (``/upload/agent`` rejects a banned hotkey
    before any expensive chain/payment work) and surfaced on the read path
    (``/retrieval/agent-by-hotkey``). Created out-of-band by the owner via
    ``scripts/ban_hotkey.py``. Backroom can inspect active rows and remove one
    exact gate through the authenticated admin API; there is no public write
    surface.
    """

    __tablename__ = "banned_hotkeys"

    hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    """SS58 hotkey of the banned miner. Primary key (a hotkey is banned once)."""

    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Free-text audit note (e.g. "confirmed copy of agent <id>"). Nullable."""

    banned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """When the ban was recorded (UTC)."""


class HotkeyBanAudit(Base):
    """Append-only audit of operator changes to hotkey-level bans.

    The active upload gate remains the compact ``banned_hotkeys`` table.  This
    ledger preserves the row an operator removed, together with the signed-in
    Backroom identity and public-safe reason, so an unban never erases its own
    evidence.
    """

    __tablename__ = "hotkey_ban_audit"

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    previous_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_banned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("action = 'unban'", name="hotkey_ban_audit_action"),
        Index("hotkey_ban_audit_hotkey_recorded_idx", "hotkey", "recorded_at"),
    )


class ScoreAuditEntry(Base):
    """One append-only, hash-chained entry in the public score audit log.

    Every scoring *event* (a validator recording a score, and an agent
    finalizing at the k=3 median) appends one immutable row here, in the same
    transaction as the score write. Unlike ``scores`` (which is UPSERTed per
    ``(agent, validator)`` and so reflects only the *current* score), this table
    is never updated or deleted — it is the durable, ordered history.

    Tamper-evidence is a hash chain: ``entry_hash`` = SHA-256 over the entry's
    canonical JSON (which embeds ``prev_hash``), and ``prev_hash`` is the
    previous entry's ``entry_hash`` (genesis = 64 zeros). Editing or removing any
    historical entry breaks every subsequent link, so a public consumer that
    replays the chain can prove nothing was silently rewritten. Each ``score``
    entry also carries the validator's sr25519 ``signature`` verbatim, so an
    entry is independently authenticatable against the published validator key —
    the log adds ordering + immutability on top of the already-signed payload.
    """

    __tablename__ = "score_audit_log"

    seq: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    """Monotonic append order (BIGSERIAL on Postgres, INTEGER rowid on SQLite)."""

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """Agent the event is about. Not FK-bound — the log outlives the agent row
    (agents may be pruned; the audit history must not cascade away)."""

    validator_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Reporting validator for a ``score`` event; null for an ``agent_finalized``
    event (which is the platform's own median computation, not one validator's)."""

    event: Mapped[str] = mapped_column(Text, nullable=False)
    """Event kind: ``score`` (one validator's signed score) or ``agent_finalized``
    (quorum reached; the median + participating validators)."""

    payload: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    """The event's immutable content, JSON. For ``score``: the full signed tuple
    (run_id, seed, composite, tool/memory means, median_ms, n, signature,
    generated_at). For ``agent_finalized``: median_composite, quorum, the
    scoring validators, and the pinned dataset. Hashed into ``entry_hash``."""

    prev_hash: Mapped[str] = mapped_column(Text, nullable=False)
    """The previous entry's ``entry_hash`` (hex); ``"0" * 64`` for the genesis."""

    entry_hash: Mapped[str] = mapped_column(Text, nullable=False)
    """SHA-256 (hex) over this entry's canonical JSON, which embeds ``prev_hash``.
    The chain link a public verifier recomputes to detect tampering."""

    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """When the platform appended the entry (UTC). Part of the hashed content."""

    __table_args__ = (
        UniqueConstraint("entry_hash", name="score_audit_log_entry_hash_key"),
        Index("score_audit_log_agent_id_idx", "agent_id"),
        # Admission probes filter one exact event string per agent; see the
        # 2026_10_06 migration of the same name.
        Index("score_audit_log_event_agent_idx", "event", "agent_id"),
        # Latest retest lifecycle probe per validator (``DISTINCT ON (agent_id)
        # ... ORDER BY agent_id, seq DESC``). Kept in step with
        # ``ditto.db.queries.audit.SCORE_RETEST_EVENTS`` and
        # ``2026_12_12_index_score_audit_validator_retest_latest.py``.
        Index(
            "score_audit_log_validator_retest_latest_idx",
            "validator_hotkey",
            "agent_id",
            text("seq DESC"),
            postgresql_where=text(
                "validator_hotkey IS NOT NULL "
                "AND event IN ("
                "'score_retest_queued', "
                "'score_retest_requested', "
                "'score_invalidated', "
                "'score_retest_released'"
                ")"
            ),
        ),
    )


class EfficiencyBonusSettingsRevision(Base):
    """Append-only, operator-audited relative-efficiency-bonus policy revision.

    The hot-swappable successor to the ``DITTO_EFFICIENCY_BONUS_*`` boot env
    (:class:`ditto.api_server.config.EfficiencyBonusConfig`): each row freezes a
    full policy (both booleans + all eight numeric knobs) as JSON, and the
    compute path reads the latest one at run time (short TTL) so a backroom
    change lands with no redeploy. Rows are **append-only**: nothing UPDATEs or
    deletes one, so the audit trail is complete. When no row exists the env seed
    governs, so an untouched deployment is byte-identical to pre-change.

    Scope is subnet-global (only ``*``); the column mirrors the other revision
    tables' shape and leaves room for future per-board scoping. The frozen knobs
    that reproduce a published bonus live on ``efficiency_cohort_snapshots``, not
    here, so changing this policy never mutates an already-frozen snapshot.
    """

    __tablename__ = "efficiency_bonus_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "scope = '*' OR length(scope) BETWEEN 1 AND 63",
            name="efficiency_bonus_settings_scope_check",
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="efficiency_bonus_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="efficiency_bonus_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="efficiency_bonus_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="efficiency_bonus_settings_actor_check",
        ),
        Index(
            "efficiency_bonus_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="efficiency_bonus_settings_scope_parent_key",
        ),
    )


class ContinualRetestSettingsRevision(Base):
    """Append-only operator policy for continual aggregation and idle waves."""

    __tablename__ = "continual_retest_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="continual_retest_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="continual_retest_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="continual_retest_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="continual_retest_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="continual_retest_settings_actor_check",
        ),
        Index(
            "continual_retest_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="continual_retest_settings_scope_parent_key",
        ),
    )


class TreasuryFundingReconciliation(Base):
    """Private immutable operator observations, never spend/public-proof authority."""

    __tablename__ = "treasury_funding_reconciliations"
    purchase_id: Mapped[str] = mapped_column(Text, primary_key=True)
    payment_reference: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    payload: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class TreasuryManualBridgeState(Base):
    __tablename__ = "treasury_manual_bridge_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class TreasuryManualTransfer(Base):
    __tablename__ = "treasury_manual_transfers"
    request_id: Mapped[str] = mapped_column(Text, primary_key=True)
    envelope: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    report: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    receipt: Mapped[dict | None] = mapped_column(_JSON_VARIANT)
    last_error: Mapped[str | None] = mapped_column(Text)
    dispatch_attempted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','dispatched','pending','audit_pending',"
            "'published','failed','refused')",
            name="treasury_manual_status",
        ),
        CheckConstraint(
            "length(digest)=64 AND length(actor) BETWEEN 1 AND 254",
            name="treasury_manual_identity",
        ),
        Index("treasury_manual_unfinished", "status", "created_at"),
    )


class TreasuryRuntimeRevision(Base):
    """Append-only public approvals and guarded producer mode; never signer custody."""

    __tablename__ = "treasury_runtime_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint("parent_revision >= 0", name="treasury_runtime_parent_check"),
        CheckConstraint(
            "length(checksum) = 64", name="treasury_runtime_checksum_check"
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="treasury_runtime_reason_check",
        ),
        UniqueConstraint("parent_revision", name="treasury_runtime_parent_key"),
    )


class TreasurySettingsRevision(Base):
    """Append-only shadow policy; no validator or signer consumes it."""

    __tablename__ = "treasury_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("parent_revision >= 0", name="treasury_settings_parent_check"),
        CheckConstraint(
            "length(checksum) = 64", name="treasury_settings_checksum_check"
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="treasury_settings_reason_check"
        ),
        UniqueConstraint("parent_revision", name="treasury_settings_parent_key"),
    )


class CleanBoardSettingsRevision(Base):
    """Append-only operator policy for the clean-board partial burn (#2911).

    Append-only like every other emission-affecting control: after an
    unexpected weight vector the question is "what was the policy at the
    time", and only a revision log answers it.
    """

    __tablename__ = "clean_board_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="clean_board_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="clean_board_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="clean_board_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="clean_board_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="clean_board_settings_actor_check",
        ),
        Index(
            "clean_board_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="clean_board_settings_scope_parent_key",
        ),
    )


class BurnSettingsRevision(Base):
    """Append-only operator policy for the subnet-owner emission burn.

    One scalar (``burn_share``) that the scoring ledger serves to every
    validator, replacing a constant that previously required a validator release
    to move. Append-only for the same reason every other emission-affecting
    control here is: the question after an unexpected weight vector is always
    "what was the policy at the time", and only a revision log answers it.
    """

    __tablename__ = "burn_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="burn_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="burn_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="burn_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="burn_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="burn_settings_actor_check",
        ),
        Index(
            "burn_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="burn_settings_scope_parent_key",
        ),
    )


class TrackShareSettingsRevision(Base):
    """Append-only operator split of emission across competition tracks.

    Shaped exactly like :class:`BurnSettingsRevision`: one policy object the
    scoring ledger serves to every validator as ``track_shares_bps``. Unset
    (no row, or a row whose map is null) leaves validators on their compiled
    memory-only split. See :mod:`ditto.api_models.track_share_settings`.
    """

    __tablename__ = "track_share_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="track_share_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="track_share_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="track_share_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="track_share_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="track_share_settings_actor_check",
        ),
        Index(
            "track_share_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="track_share_settings_scope_parent_key",
        ),
    )


class EmissionAllocationRevision(Base):
    """Append-only typed-weights split of total miner emission (SN-350).

    One revision names burn, every paid track and every Gamma bucket as integer
    basis points summing to 10000. Platform derives the burn share, track map
    and Gamma bucket allocation validators fold and writes any that changed as
    revisions of their own settings in the same transaction; the three
    ``*_settings_revision`` columns record which of those revisions were in
    force after the write. See :mod:`ditto.api_models.emission_allocation`.
    """

    __tablename__ = "emission_allocation_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    allocation: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    served: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    burn_settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    track_share_settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    treasury_settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "parent_revision >= 0",
            name="emission_allocation_parent_revision_check",
        ),
        CheckConstraint(
            "burn_settings_revision >= 0 AND track_share_settings_revision >= 0 "
            "AND treasury_settings_revision >= 0",
            name="emission_allocation_settings_revision_check",
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="emission_allocation_checksum_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="emission_allocation_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="emission_allocation_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="emission_allocation_parent_key",
        ),
    )


class EmissionEligibilitySettingsRevision(Base):
    """Append-only operator posture binding emissions to a terminal review.

    Shaped exactly like :class:`BurnSettingsRevision` because it has the same
    blast radius: it decides which scored artifacts the validator fold may pay.
    ``enforcement`` ships ``off``, so a row must exist before anything is
    withheld and the log answers "who turned this on, when, and why".

    See :mod:`ditto.api_models.emission_eligibility`.
    """

    __tablename__ = "emission_eligibility_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="emission_eligibility_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="emission_eligibility_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="emission_eligibility_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="emission_eligibility_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="emission_eligibility_actor_check",
        ),
        Index(
            "emission_eligibility_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="emission_eligibility_scope_parent_key",
        ),
    )


class EmissionEligibilityShadowRecord(Base):
    """Append-only rehearsal: one artifact ``enforce`` would have withheld.

    Written while the posture is ``shadow`` (and, for an audit trail, while it is
    ``enforce``), so an operator can read the exact blast radius of flipping the
    switch before flipping it -- and afterwards, read why a row left the fold.

    One row per ``(agent_id, bench_version, policy_revision, window_start)``:
    validators poll the ledger every 30 seconds, so without that key this table
    would grow by the size of the withheld set twice a minute. The unique index
    makes the write an idempotent ``ON CONFLICT DO NOTHING``.
    """

    __tablename__ = "emission_eligibility_shadow_records"

    record_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    """NOT NULL on purpose: it is part of the idempotency key below, and a
    nullable column would let every 30-second validator poll insert another
    row (``NULL`` never conflicts with ``NULL`` in Postgres)."""
    state: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    enforcement: Mapped[str] = mapped_column(Text, nullable=False)
    window_start: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$'",
            name="emission_eligibility_shadow_sha_check",
        ),
        CheckConstraint(
            "enforcement IN ('off', 'shadow', 'enforce')",
            name="emission_eligibility_shadow_enforcement_check",
        ),
        CheckConstraint(
            "length(policy_checksum) = 64",
            name="emission_eligibility_shadow_checksum_check",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "policy_revision",
            "window_start",
            name="emission_eligibility_shadow_window_key",
        ),
        Index(
            "emission_eligibility_shadow_window_idx",
            "window_start",
            "created_at",
        ),
        Index("emission_eligibility_shadow_agent_idx", "agent_id", "created_at"),
    )


class QueuePolicySettingsRevision(Base):
    """Append-only operator policy for the validator queue.

    Cohort sizing, the per-validator fresh-vs-cohort lane split, the provisional
    contender lane, and the previous-generation carryover gate. Each revision
    stores the WHOLE policy rather than a diff, so any historical revision is
    reconstructable on its own and a read never merges partial revisions.

    Fields are consumed on three different schedules -- frozen at rollout start,
    live-but-rollout-locked, and plain live. See
    ``ditto.api_models.queue_policy_settings`` for which is which and why it
    matters.
    """

    __tablename__ = "queue_policy_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="queue_policy_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64",
            name="queue_policy_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="queue_policy_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="queue_policy_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="queue_policy_settings_actor_check",
        ),
        Index(
            "queue_policy_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="queue_policy_settings_scope_parent_key",
        ),
    )


class ScreeningReviewDeadlineActivation(Base):
    """Immutable schedule for a v13 verification window, separate from policy text.

    An exact submission window may cite only an activation recorded and active
    before its published start event. No writer or terminal decision consumes
    this table yet; activation is a separate reviewed step.
    """

    __tablename__ = "screening_review_deadline_activations"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # The historical policy_digest column pins the worker's module manifest.
    # Keep the normative document hash separate so a rotation cannot be
    # mistaken for a change to published policy text.
    policy_digest: Mapped[str] = mapped_column(Text, nullable=False)
    policy_document_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    activate_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("policy_version >= 13", name="srda_policy_check"),
        CheckConstraint("length(policy_digest) = 64", name="srda_digest_check"),
        CheckConstraint(
            "policy_document_digest IS NULL OR length(policy_document_digest) = 64",
            name="srda_document_digest_check",
        ),
        CheckConstraint(
            "window_seconds BETWEEN 3600 AND 604800", name="srda_window_check"
        ),
        CheckConstraint("activate_at >= created_at", name="srda_no_backdate_check"),
        CheckConstraint("length(trim(reason)) >= 8", name="srda_reason_check"),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120", name="srda_actor_check"
        ),
        Index("srda_policy_activate_idx", "policy_version", "activate_at", "revision"),
    )


class ScreeningReviewWindow(Base):
    """Explicit immutable start/deadline for one exact submission and policy.

    A configured V13 first-claim writer binds this to one exact artifact and
    prior activation in the claim transaction. It does not finalize a review;
    a finalizer may not infer a window from age.
    """

    __tablename__ = "screening_review_windows"

    window_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    first_attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    activation_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    manifest_digest: Mapped[str] = mapped_column(Text, nullable=False)
    start_event: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["first_attempt_id"], ["screening_attempts.attempt_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["activation_revision"],
            ["screening_review_deadline_activations.revision"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("agent_id", "policy_version", name="srw_agent_policy_key"),
        CheckConstraint("length(artifact_sha256) = 64", name="srw_artifact_check"),
        CheckConstraint("length(manifest_digest) = 64", name="srw_manifest_check"),
        CheckConstraint("policy_version >= 13", name="srw_policy_check"),
        CheckConstraint("length(trim(start_event)) >= 3", name="srw_event_check"),
        CheckConstraint("deadline_at > started_at", name="srw_deadline_check"),
    )


class ScreenerPolicyActivation(Base):
    """Append-only schedule for raising the required screening-policy version.

    Screening policy text ships with the deployed Platform/worker build (the
    build implements every version up to ``SCREENING_POLICY_VERSION``), but the
    version the queue REQUIRES is a subnet decision with a fairness timeline:
    miners must get equal notice that the rules are changing, so the newest
    text activates on a schedule instead of at deploy time. Until a scheduled
    activation is due, the platform requires ``SCREENING_FLOOR_POLICY_VERSION``
    and dual-text workers screen under that older version; when ``activate_at``
    passes, the required version rises to ``target_policy_version``. Fresh and
    stale non-scored work re-enters on the usual criteria; existing board scores
    need an explicit one-at-a-time rollout release, so activation cannot erase
    the leaderboard while rescreens are pending.

    Each revision stores the whole schedule decision (never a diff), so the
    operator audit trail is complete and immutable. The newest revision whose
    ``activate_at`` has passed governs; a newer not-yet-due revision never
    pulls the required version down.
    """

    __tablename__ = "screener_policy_activations"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    target_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    activate_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    rescreen_scored: Mapped[bool] = mapped_column(Boolean, nullable=False)
    canary_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "target_policy_version >= 1",
            name="screener_policy_activation_target_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="screener_policy_activation_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="screener_policy_activation_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="screener_policy_activation_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="screener_policy_activation_parent_key",
        ),
    )


class ScoredPolicyRescreenRelease(Base):
    """One operator-released scored submission in a policy rollout.

    Policy activation changes what new work must attest; it must not erase the
    currently earned board while that new policy is being tested. A bounded
    release window holds at most four score-preserving rescreens: ``pending``
    is claimable, ``running`` is attached to exactly one screening attempt,
    ``paused`` needs an explicit retry and blocks the window from widening,
    while ``terminal`` frees one slot for the next ranked submission.
    """

    __tablename__ = "scored_policy_rescreen_releases"

    release_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    activation_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    target_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    attempt_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    review_settings_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["activation_revision"],
            ["screener_policy_activations.revision"],
            ondelete="RESTRICT",
            name="scored_policy_rescreen_releases_activation_fkey",
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="scored_policy_rescreen_releases_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
            name="scored_policy_rescreen_releases_attempt_fkey",
        ),
        ForeignKeyConstraint(
            ["review_settings_revision"],
            ["screener_review_settings_revisions.revision"],
            ondelete="RESTRICT",
            name="scored_policy_rescreen_releases_review_settings_fkey",
        ),
        CheckConstraint(
            "target_policy_version >= 1 AND position >= 1",
            name="scored_policy_rescreen_releases_position_check",
        ),
        CheckConstraint(
            "state IN ('pending', 'running', 'paused', 'terminal')",
            name="scored_policy_rescreen_releases_state_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="scored_policy_rescreen_releases_actor_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="scored_policy_rescreen_releases_reason_check",
        ),
        UniqueConstraint(
            "activation_revision",
            "agent_id",
            name="scored_policy_rescreen_releases_activation_agent_key",
        ),
        UniqueConstraint(
            "attempt_id",
            name="scored_policy_rescreen_releases_attempt_key",
        ),
        Index(
            "scored_policy_rescreen_releases_active_idx",
            "activation_revision",
            "target_policy_version",
            "state",
            "position",
        ),
    )


class ScoredScreeningSnapshotRestoration(Base):
    """Append-only audit for restoring a scored row displaced by a rescreen.

    The displaced attempt remains untouched. This row records the exact prior
    successful attempt whose policy attestation was restored, plus the score
    quorum observed while the agent row was locked.
    """

    __tablename__ = "scored_screening_snapshot_restorations"

    restoration_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    displaced_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    restored_attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False
    )
    source_activation_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    current_activation_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    source_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    target_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    previous_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    restored_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    score_count: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="scored_screening_restorations_agent_id_fkey",
        ),
        ForeignKeyConstraint(
            ["displaced_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
            name="scored_screening_restorations_displaced_attempt_fkey",
        ),
        ForeignKeyConstraint(
            ["restored_attempt_id"],
            ["screening_attempts.attempt_id"],
            ondelete="RESTRICT",
            name="scored_screening_restorations_restored_attempt_fkey",
        ),
        CheckConstraint(
            "source_policy_version > target_policy_version",
            name="scored_screening_restorations_policy_order_check",
        ),
        CheckConstraint(
            "restored_policy_version <= target_policy_version",
            name="scored_screening_restorations_restored_policy_check",
        ),
        CheckConstraint(
            "bench_version > 0 AND score_count >= 3",
            name="scored_screening_restorations_score_check",
        ),
        CheckConstraint(
            "previous_status IN ('screening_failed', 'rejected')",
            name="scored_screening_restorations_previous_status_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="scored_screening_restorations_actor_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="scored_screening_restorations_reason_check",
        ),
        UniqueConstraint(
            "displaced_attempt_id",
            name="scored_screening_restorations_displaced_attempt_key",
        ),
        Index("scored_screening_restorations_batch_idx", "batch_id", "created_at"),
    )


class InferenceConcurrencySettingsRevision(Base):
    """Append-only operator policy for hosted inference admission.

    Governs chat budgets plus how many hosted chat and embedding requests may be
    in flight per ticket, per validator, and fleet-wide. The local-Ollama lane
    used by bench_version 2-6 is not reachable from this table.

    Each revision stores the WHOLE policy rather than a diff, so any historical
    revision is reconstructable on its own and a read never merges partials. See
    ``ditto.api_models.inference_concurrency_settings`` for the bounds and why
    the shipped defaults sit above what the validator will ever ask for.
    """

    __tablename__ = "inference_concurrency_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "scope = '*'", name="inference_concurrency_settings_scope_check"
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="inference_concurrency_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="inference_concurrency_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="inference_concurrency_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="inference_concurrency_settings_actor_check",
        ),
        Index(
            "inference_concurrency_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="inference_concurrency_settings_scope_parent_key",
        ),
    )


class ScoringLeaseSettingsRevision(Base):
    """Append-only operator policy for scoring lease clocks (#1156).

    Governs the deadline stamped on NEW canonical scoring and score-retest
    replacement tickets. A live ticket keeps the deadline it was minted with.
    Each revision stores the whole policy; see
    ``ditto.api_models.scoring_lease_settings`` for the bounds.
    """

    __tablename__ = "scoring_lease_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="scoring_lease_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64", name="scoring_lease_settings_checksum_check"
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="scoring_lease_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="scoring_lease_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="scoring_lease_settings_actor_check",
        ),
        Index(
            "scoring_lease_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="scoring_lease_settings_scope_parent_key",
        ),
    )


class ValidatorSlotSettingsRevision(Base):
    """Append-only, operator-audited concurrent-benchmark-slot policy revision.

    A validator advertises its own slot capacity in the heartbeat (bounded to
    eight by the protocol) and the platform used to honor it unconditionally.
    Each row here freezes a full policy as JSON -- the per-validator cap plus the
    disk-utilization circuit breaker -- and ticket dispatch reads the latest one
    at run time (short TTL) so an operator can cap or ramp fleet parallelism from
    backroom with no redeploy. Rows are **append-only**: nothing UPDATEs or
    deletes one, so the audit trail of every cap change is complete.

    When no row exists the module default in
    ``ditto.api_server.validator_slot_settings`` governs (cap 2), which is also
    the fallback for every failure path -- an unreadable policy holds the fleet
    conservative rather than uncapping it.

    Scope is subnet-global (only ``*``); the column mirrors the other revision
    tables' shape and leaves room for future per-validator scoping.
    """

    __tablename__ = "validator_slot_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "scope = '*' OR length(scope) BETWEEN 1 AND 63",
            name="validator_slot_settings_scope_check",
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="validator_slot_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="validator_slot_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="validator_slot_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="validator_slot_settings_actor_check",
        ),
        Index(
            "validator_slot_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        # The optimistic-concurrency key: two writers that both read revision N
        # as current cannot both append a child of N.
        UniqueConstraint(
            "scope",
            "parent_revision",
            name="validator_slot_settings_scope_parent_key",
        ),
    )


class ArtifactFetchAudit(Base):
    """One durable record of a served artifact — bytes or a presigned URL.

    Every path that hands a caller miner source (the tarball, a source file, a
    source diff) or a presigned URL to it appends one row here. Before this
    table the only trace of an artifact fetch was a stdout line, so an artifact
    leak could be observed in its consequences and never attributed to a
    fetcher. This is the forensic record that answers "who fetched this
    artifact, and when".

    Insert-only and *not* FK-bound to ``agents``: the record must outlive the
    submission it describes, exactly as :class:`ScoreAuditEntry` does. An agent
    row may be pruned; the history of who read its source must not cascade away.

    Deliberately *not* hash-chained. :class:`ScoreAuditEntry` serializes every
    append on a ``FOR UPDATE`` head lock to keep one linear chain; that is the
    right trade for a public tamper-evident score projection, and the wrong one
    for a read-path audit, where it would turn concurrent artifact fetches into
    a queue behind a single row. This table takes plain concurrent INSERTs.

    ``requester_kind`` is a closed vocabulary; ``requester_id`` is that kind's
    identity (validator hotkey, screener hotkey, admin actor) and is NULL only
    for the unauthenticated public path, where no identity exists to record.

    Distinct from :class:`ValidatorLeaseAudit`, which records lease *revocations*
    — a destructive write the platform performs on a validator. This records
    *reads* a caller performs against miner source. They share neither a
    requester model (that table is validator-only and requires a hotkey, a slot
    and a bench version on every row; fetches also arrive from an
    identity-less public route and a shared-hotkey screener fleet) nor a query
    shape, so they stay separate tables.

    One row per *fetch*, never updated. ``validator_tickets`` is keyed by
    ``(agent_id, bench_version, validator_hotkey)`` and is UPSERTed on reissue,
    so a repeated claim/fail loop collapses into one row with an inflated
    ``attempt_count`` and only the latest ``issued_at``. Because a fetch appends
    here instead, that same loop leaves one durable row per artifact hand-off —
    the per-lease history the ticket table cannot keep.
    """

    __tablename__ = "artifact_fetch_audit"

    seq: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    """Monotonic append order (BIGSERIAL on Postgres, INTEGER rowid on SQLite)."""

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """Agent whose artifact was served. Not FK-bound — see the class docstring."""

    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    """Stable identifier of the serving route, e.g. ``validator.agent_artifact``.

    A route *name*, not the request path: paths carry ids and change shape, and
    the question this column answers is "which door did they come through"."""

    requester_kind: Mapped[str] = mapped_column(Text, nullable=False)
    """``validator`` | ``screener`` | ``admin`` | ``public`` | ``miner`` |
    ``generator_scorer``."""

    requester_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Hotkey (validator/screener/miner) or admin actor. NULL only for ``public``."""

    requester_instance_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Screener worker instance within the shared-hotkey fleet, when known.

    ``SCREENER_HOTKEY`` is one shared string across an autoscaled fleet, so the
    hotkey alone cannot say *which* worker read the source. NULL means the
    caller did not identify its instance — an attribution gap, not an error."""

    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    """The claim this fetch was bound to: a screening ``attempt_id`` today.

    Validator leases have no surrogate id — ``validator_tickets`` is keyed by
    ``(agent_id, validator_hotkey)``, both already recorded above — so the
    ticket is identified by that pair plus :attr:`bench_version`."""

    bench_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Benchmark era of the authorizing validator ticket, when there was one."""

    artifact_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Digest of the artifact served, so a leaked copy can be matched to a fetch."""

    source_ip: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Peer address when the ASGI transport exposed one; NULL when it did not."""

    detail: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    """Route-specific extras (the source path read, the diff side, ...)."""

    fetched_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    """When the artifact was served (UTC)."""

    __table_args__ = (
        CheckConstraint(
            "requester_kind IN ("
            "'validator', 'screener', 'admin', 'public', 'miner', 'generator_scorer'"
            ")",
            name="artifact_fetch_audit_requester_kind_check",
        ),
        CheckConstraint(
            "(requester_kind = 'public') = (requester_id IS NULL)",
            name="artifact_fetch_audit_requester_id_presence_check",
        ),
        CheckConstraint(
            "bench_version IS NULL OR bench_version > 0",
            name="artifact_fetch_audit_bench_version_check",
        ),
        # "Who fetched this agent's artifact, newest first" — the question asked
        # first when a specific submission is suspected of having leaked.
        Index(
            "artifact_fetch_audit_agent_idx",
            "agent_id",
            "fetched_at",
        ),
        # "Everything served for this exact artifact digest" — covers both
        # agent tarballs and generator source archives by SHA-256.
        Index(
            "artifact_fetch_audit_sha_idx",
            "artifact_sha256",
            "fetched_at",
        ),
        # "Everything this requester ever fetched" — the pivot from a suspected
        # agent to the full reach of whoever fetched it.
        Index(
            "artifact_fetch_audit_requester_idx",
            "requester_kind",
            "requester_id",
            "fetched_at",
        ),
        # Bare time-range sweeps ("everything fetched during the leak window").
        Index(
            "artifact_fetch_audit_fetched_idx",
            "fetched_at",
            "seq",
        ),
        # Fleet-wide validator source-fetch summaries over a bounded window.
        Index(
            "artifact_fetch_audit_validator_fetched_idx",
            "fetched_at",
            postgresql_where=text("requester_kind = 'validator'"),
        ),
    )


class OwnerAttestation(Base):
    """One cryptographically-proven owner link.

    Rows live on the ``owner_attestations`` table.

    Two hotkeys declared to be the same operator, with **both** endpoints
    having signed. Each half is proved by either that hotkey itself or the
    coldkey bound to it by payment records; the key kind is recorded per side
    so a reviewer can grade the evidence. Signatures are retained verbatim so
    any reviewer -- or any miner disputing a hold -- can re-verify the claim
    offline without trusting this table.

    The pair is stored in canonical (sorted) order as ``hotkey_lo`` /
    ``hotkey_hi``. The link is **symmetric**: it says one operator holds both
    keys, and both key holders consented. Symmetry is safe precisely because
    both halves are signed -- an attacker cannot mint an edge naming a hotkey
    they do not control, in either direction. ``lo``/``hi`` carry no meaning
    beyond giving the pair exactly one representation.

    Active links are authoritative same-operator evidence for copy screening,
    queue-capacity serialization, and one-slot-per-owner emission
    partitioning. The score ledger retains each underlying submission while
    selecting only the linked owner's best eligible row for emissions.
    """

    __tablename__ = "owner_attestations"

    attestation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    """Surrogate key."""

    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    """Subnet the attestation was minted for. Signed, so it cannot be replayed
    onto another subnet running this software."""

    hotkey_lo: Mapped[str] = mapped_column(Text, nullable=False)
    """Lexicographically smaller of the two linked hotkeys."""

    hotkey_hi: Mapped[str] = mapped_column(Text, nullable=False)
    """Lexicographically larger of the two linked hotkeys."""

    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    """Single-use value bound into both signed payloads. Uniquely indexed: this
    is the replay guard, so a captured attestation cannot be submitted twice."""

    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """Miner-supplied mint time, signed. Bounds the mint-to-submit window."""

    lo_key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    """``hotkey`` or ``coldkey`` -- which key proved the ``lo`` half."""

    lo_signer: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 that actually signed the ``lo`` half. Equals ``hotkey_lo`` for a
    hotkey proof, or the payment-bound coldkey for a coldkey proof."""

    lo_signature: Mapped[str] = mapped_column(Text, nullable=False)
    """sr25519 signature for the ``lo`` half, lowercase hex, 128 chars."""

    hi_key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    """``hotkey`` or ``coldkey`` -- which key proved the ``hi`` half."""

    hi_signer: Mapped[str] = mapped_column(Text, nullable=False)
    """SS58 that actually signed the ``hi`` half."""

    hi_signature: Mapped[str] = mapped_column(Text, nullable=False)
    """sr25519 signature for the ``hi`` half, lowercase hex, 128 chars."""

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    """Row insertion time. The authoritative "link became active" instant --
    ``issued_at`` is miner-supplied and only loosely trusted."""

    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    """When the link stopped counting, or ``NULL`` while active.

    Revocation is **prospective**. Submissions already screened under an active
    link keep their decision: screening is a point-in-time adjudication, and
    re-holding already-scored agents on a later revocation would punish
    reliance and destabilise the ledger. The row is never deleted, so the
    window during which the link was live stays auditable.
    """

    revoked_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Who revoked: an operator actor, or the endpoint that withdrew."""

    revoked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Free-text rationale recorded at revocation."""

    __table_args__ = (
        UniqueConstraint("nonce", name="owner_attestations_nonce_key"),
        CheckConstraint(
            "hotkey_lo < hotkey_hi",
            name="owner_attestations_canonical_order",
        ),
        CheckConstraint(
            "lo_key_kind IN ('hotkey', 'coldkey')",
            name="owner_attestations_lo_key_kind_check",
        ),
        CheckConstraint(
            "hi_key_kind IN ('hotkey', 'coldkey')",
            name="owner_attestations_hi_key_kind_check",
        ),
        CheckConstraint(
            "length(lo_signature) = 128",
            name="owner_attestations_lo_signature_check",
        ),
        CheckConstraint(
            "length(hi_signature) = 128",
            name="owner_attestations_hi_signature_check",
        ),
        CheckConstraint(
            "(revoked_at IS NULL) = (revoked_by IS NULL)",
            name="owner_attestations_revocation_pair",
        ),
        # At most one *active* link per pair. Canonical ordering means this
        # constrains the unordered pair, not one arrangement of it. A revoked
        # link can be re-established with a fresh nonce.
        Index(
            "owner_attestations_active_pair_idx",
            "netuid",
            "hotkey_lo",
            "hotkey_hi",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        # The screening-time resolution reads both columns; the link is
        # symmetric so neither side is privileged.
        Index("owner_attestations_lo_idx", "netuid", "hotkey_lo"),
        Index("owner_attestations_hi_idx", "netuid", "hotkey_hi"),
    )


class NameClaim(Base):
    """One signed reservation of a public miner handle.

    Rows live on the ``name_claims`` table.

    A miner signs a claim over a normalized name stem (``jupiter`` covers
    ``Jupiter-ditto-v10``). Other miners who already have a scored
    payment-owner family endorse it. Once the endorsement threshold is
    met the stem is reserved to the claimant's owner family: new uploads
    that collide are rejected, and existing collisions are marked
    disputed on the public board.

    This table is **not** an input to emission-slot allocation. The
    reservation is a public-name control only.
    """

    __tablename__ = "name_claims"

    claim_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    name_stem: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_signer: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_signature: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    upheld_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    withdrawn_signer: Mapped[str | None] = mapped_column(Text, nullable=True)
    withdrawn_signature: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("nonce", name="name_claims_nonce_key"),
        CheckConstraint(
            "status IN ('pending', 'upheld', 'withdrawn')",
            name="name_claims_status_check",
        ),
        CheckConstraint(
            "claimant_key_kind IN ('hotkey', 'coldkey')",
            name="name_claims_key_kind_check",
        ),
        CheckConstraint(
            "length(claimant_signature) = 128",
            name="name_claims_signature_check",
        ),
        CheckConstraint(
            "length(name_stem) BETWEEN 3 AND 64",
            name="name_claims_stem_length_check",
        ),
        CheckConstraint(
            "name_stem ~ '^[a-z0-9]+(-[a-z0-9]+)*$'",
            name="name_claims_stem_charset_check",
        ),
        CheckConstraint(
            "(status = 'upheld') = (upheld_at IS NOT NULL)",
            name="name_claims_upheld_pair",
        ),
        CheckConstraint(
            "(status = 'withdrawn') = (withdrawn_at IS NOT NULL)",
            name="name_claims_withdrawn_pair",
        ),
        Index(
            "name_claims_active_stem_idx",
            "netuid",
            "name_stem",
            unique=True,
            postgresql_where=text("status IN ('pending', 'upheld')"),
        ),
        Index("name_claims_status_idx", "netuid", "status"),
        Index("name_claims_claimant_idx", "netuid", "claimant_hotkey"),
    )


class NameClaimEndorsement(Base):
    """One entrenched-miner endorsement of a handle claim."""

    __tablename__ = "name_claim_endorsements"

    endorsement_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    endorser_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    endorser_owner_root: Mapped[str] = mapped_column(Text, nullable=False)
    endorser_key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    endorser_signer: Mapped[str] = mapped_column(Text, nullable=False)
    endorser_signature: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["claim_id"],
            ["name_claims.claim_id"],
            ondelete="CASCADE",
            name="name_claim_endorsements_claim_id_fkey",
        ),
        UniqueConstraint("nonce", name="name_claim_endorsements_nonce_key"),
        UniqueConstraint(
            "claim_id",
            "endorser_owner_root",
            name="name_claim_endorsements_owner_key",
        ),
        CheckConstraint(
            "endorser_key_kind IN ('hotkey', 'coldkey')",
            name="name_claim_endorsements_key_kind_check",
        ),
        CheckConstraint(
            "length(endorser_signature) = 128",
            name="name_claim_endorsements_signature_check",
        ),
        Index(
            "name_claim_endorsements_claim_idx",
            "claim_id",
            "created_at",
        ),
    )


class MinerAvatar(Base):
    """One current profile picture per miner hotkey."""

    __tablename__ = "miner_avatars"

    miner_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("nonce", name="miner_avatars_nonce_key"),
        CheckConstraint("length(sha256) = 64", name="miner_avatars_sha256_check"),
        CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'image/webp')",
            name="miner_avatars_content_type_check",
        ),
    )


class MinerAvatarNonce(Base):
    """Replay log for signed avatar set/clear nonces."""

    __tablename__ = "miner_avatar_nonces"

    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class MinerProfile(Base):
    """Optional public miner profile fields (socials). Identity is the hotkey."""

    __tablename__ = "miner_profiles"

    miner_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    x_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    discord_handle: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "x_url IS NULL OR length(x_url) BETWEEN 8 AND 200",
            name="miner_profiles_x_url_len",
        ),
        CheckConstraint(
            "github_url IS NULL OR length(github_url) BETWEEN 8 AND 200",
            name="miner_profiles_github_url_len",
        ),
        CheckConstraint(
            "discord_handle IS NULL OR length(discord_handle) BETWEEN 2 AND 32",
            name="miner_profiles_discord_len",
        ),
        CheckConstraint(
            "discord_handle IS NULL OR discord_handle ~ '^[A-Za-z0-9._]{2,32}$'",
            name="miner_profiles_discord_charset",
        ),
    )


class MinerSession(Base):
    """One signed-in miner capability grant (dashboard, MCP, or CLI)."""

    __tablename__ = "miner_sessions"

    session_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "label IN ('dashboard', 'mcp', 'cli')",
            name="miner_sessions_label_check",
        ),
        CheckConstraint(
            "length(scopes) BETWEEN 1 AND 200",
            name="miner_sessions_scopes_len",
        ),
        CheckConstraint(
            "length(miner_hotkey) BETWEEN 47 AND 48",
            name="miner_sessions_hotkey_len",
        ),
        Index("miner_sessions_hotkey_idx", "miner_hotkey", "expires_at"),
    )


class MinerSessionToken(Base):
    """One issued bearer for a miner session. Hash only; never the raw token."""

    __tablename__ = "miner_session_tokens"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id"],
            ["miner_sessions.session_id"],
            ondelete="CASCADE",
            name="miner_session_tokens_session_id_fkey",
        ),
        CheckConstraint(
            "length(token_hash) = 64",
            name="miner_session_tokens_hash_len",
        ),
        Index("miner_session_tokens_session_idx", "session_id"),
    )


class MinerOauthClient(Base):
    """Dynamically registered public MCP OAuth client (PKCE, no secret)."""

    __tablename__ = "miner_oauth_clients"

    client_id: Mapped[str] = mapped_column(Text, primary_key=True)
    client_name: Mapped[str] = mapped_column(Text, nullable=False)
    redirect_uris: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(client_id) BETWEEN 16 AND 80",
            name="miner_oauth_clients_id_len",
        ),
        CheckConstraint(
            "length(client_name) BETWEEN 1 AND 120",
            name="miner_oauth_clients_name_len",
        ),
    )


class MinerDittoLink(Base):
    """One hotkey's Ditto product account, bound through Sign in with Ditto.

    ``ditto_user_id`` is the verified OIDC subject; the hotkey is whatever
    live miner session started the link. Many hotkeys may share one account.
    """

    __tablename__ = "miner_ditto_links"

    miner_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    ditto_user_id: Mapped[str] = mapped_column(Text, nullable=False)
    ditto_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    miner_coldkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    granted_scopes: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="openid email"
    )
    credits_spend_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    linked_via: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "length(ditto_user_id) BETWEEN 1 AND 128",
            name="miner_ditto_links_user_id_len",
        ),
        CheckConstraint(
            "linked_via IN ('dashboard', 'cli')",
            name="miner_ditto_links_linked_via_check",
        ),
        Index("miner_ditto_links_user_idx", "ditto_user_id"),
    )


class ColdkeyDittoLink(Base):
    """One coldkey's Ditto product account, bound through coldkey-signed OAuth.

    ``ditto_user_id`` is the verified OIDC subject; ``miner_coldkey`` is proved
    by a domain-tagged, nonce-protected sr25519 signature from that coldkey.
    """

    __tablename__ = "coldkey_ditto_links"

    miner_coldkey: Mapped[str] = mapped_column(Text, primary_key=True)
    ditto_user_id: Mapped[str] = mapped_column(Text, nullable=False)
    ditto_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    granted_scopes: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="openid email"
    )
    credits_spend_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    linked_via: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "length(ditto_user_id) BETWEEN 1 AND 128",
            name="coldkey_ditto_links_user_id_len",
        ),
        CheckConstraint(
            "linked_via IN ('dashboard', 'cli')",
            name="coldkey_ditto_links_linked_via_check",
        ),
        Index("coldkey_ditto_links_user_idx", "ditto_user_id"),
    )


class ColdkeyDittoLinkNonce(Base):
    """Used nonces for coldkey-signed Ditto OAuth actions (replay protection)."""

    __tablename__ = "coldkey_ditto_link_nonces"

    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('start', 'confirm', 'unlink', 'status')",
            name="coldkey_ditto_link_nonces_action_check",
        ),
        Index("coldkey_ditto_link_nonces_used_at_idx", "used_at"),
    )


class MinerSeedBillingSettings(Base):
    """Miner-chosen spend caps for miner-billed POST /seed inference (SN-508).

    Keyed by ``ditto_user_id`` so one Ditto account governs caps consistently
    across every hotkey and coldkey linked to it.
    """

    __tablename__ = "miner_seed_billing_settings"

    ditto_user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    per_run_cap_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=500_000, server_default=text("500000")
    )
    """Max POST /seed spend per scoring run in micro-USD (0 pauses paid seeding)."""
    daily_cap_microusd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    """Optional rolling 24h cap across all hotkeys, retests, and dueling rounds."""
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "length(ditto_user_id) BETWEEN 1 AND 128",
            name="miner_seed_billing_settings_user_id_len",
        ),
        CheckConstraint(
            "per_run_cap_microusd >= 0 AND per_run_cap_microusd <= 10000000",
            name="miner_seed_billing_settings_per_run_cap",
        ),
        CheckConstraint(
            "daily_cap_microusd IS NULL OR "
            "(daily_cap_microusd >= 0 AND daily_cap_microusd <= 1000000000)",
            name="miner_seed_billing_settings_daily_cap",
        ),
    )


class MinerDittoLinkAttempt(Base):
    """One authorization-code round trip for a Ditto account link."""

    __tablename__ = "miner_ditto_link_attempts"

    attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    subject_kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="hotkey"
    )
    miner_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    miner_coldkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    state_hash: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[str] = mapped_column(Text, nullable=False)
    code_verifier: Mapped[str] = mapped_column(Text, nullable=False)
    client: Mapped[str] = mapped_column(Text, nullable=False)
    return_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_scopes: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="openid email"
    )
    granted_scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    credits_spend_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    ditto_user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    ditto_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    accept_token_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    accept_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    user_accepted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    browser_binding_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    confirm_token_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id"],
            ["miner_sessions.session_id"],
            ondelete="CASCADE",
            name="miner_ditto_link_attempts_session_id_fkey",
        ),
        CheckConstraint(
            "length(state_hash) = 64", name="miner_ditto_link_attempts_state_len"
        ),
        CheckConstraint(
            "client IN ('dashboard', 'cli')",
            name="miner_ditto_link_attempts_client_check",
        ),
        CheckConstraint(
            "status IN ('pending', 'identity_verified', 'authenticated', 'linked', "
            "'failed', 'expired')",
            name="miner_ditto_link_attempts_status_check",
        ),
        CheckConstraint(
            "subject_kind IN ('hotkey', 'coldkey')",
            name="miner_ditto_link_attempts_subject_kind_check",
        ),
        CheckConstraint(
            "(subject_kind = 'hotkey' AND miner_hotkey IS NOT NULL "
            "AND session_id IS NOT NULL) "
            "OR (subject_kind = 'coldkey' AND miner_coldkey IS NOT NULL)",
            name="miner_ditto_link_attempts_subject_check",
        ),
        UniqueConstraint("state_hash", name="miner_ditto_link_attempts_state_key"),
        Index("miner_ditto_link_attempts_hotkey_idx", "miner_hotkey", "created_at"),
        Index(
            "miner_ditto_link_attempts_coldkey_idx",
            "miner_coldkey",
            "created_at",
            postgresql_where=text("miner_coldkey IS NOT NULL"),
        ),
    )


class FeedbackTrackContribution(Base):
    """One Ditto feedback contribution credited to a Ditto account.

    Identity plumbing only: hotkeys resolve through miner_ditto_links at read
    time and ``weight`` is stored for a future policy that nothing reads yet.
    """

    __tablename__ = "feedback_track_contributions"

    contribution_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    ditto_user_id: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    external_ref: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    weight: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(ditto_user_id) BETWEEN 1 AND 128",
            name="feedback_track_user_id_len",
        ),
        CheckConstraint(
            "source IN ('ditto_feedback')", name="feedback_track_source_check"
        ),
        CheckConstraint(
            "kind IN ('report', 'follow_up', 'shipped')",
            name="feedback_track_kind_check",
        ),
        CheckConstraint(
            "length(external_ref) BETWEEN 1 AND 200",
            name="feedback_track_external_ref_len",
        ),
        CheckConstraint(
            "weight IS NULL OR weight >= 0", name="feedback_track_weight_nonneg"
        ),
        UniqueConstraint(
            "source", "external_ref", "kind", name="feedback_track_dedupe_key"
        ),
        Index("feedback_track_user_idx", "ditto_user_id", "recorded_at"),
    )


class MinerDeviceGrant(Base):
    """One device-authorization / MCP consent grant awaiting a hotkey signature."""

    __tablename__ = "miner_device_grants"

    grant_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    user_code: Mapped[str] = mapped_column(Text, nullable=False)
    poll_token_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False)
    ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    miner_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    oauth_client_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    redirect_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str | None] = mapped_column(Text, nullable=True)
    code_challenge: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("user_code", name="miner_device_grants_user_code_key"),
        UniqueConstraint("poll_token_hash", name="miner_device_grants_poll_token_key"),
        ForeignKeyConstraint(
            ["session_id"],
            ["miner_sessions.session_id"],
            ondelete="SET NULL",
            name="miner_device_grants_session_id_fkey",
        ),
        ForeignKeyConstraint(
            ["oauth_client_id"],
            ["miner_oauth_clients.client_id"],
            ondelete="SET NULL",
            name="miner_device_grants_client_id_fkey",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'expired', 'denied', 'consumed')",
            name="miner_device_grants_status_check",
        ),
        CheckConstraint(
            "user_code ~ '^[A-Z0-9]{4}-[A-Z0-9]{4}$'",
            name="miner_device_grants_user_code_fmt",
        ),
        CheckConstraint(
            "ttl_seconds BETWEEN 3600 AND 2592000",
            name="miner_device_grants_ttl_range",
        ),
        CheckConstraint(
            "poll_token_hash IS NULL OR length(poll_token_hash) = 64",
            name="miner_device_grants_poll_hash_len",
        ),
        Index("miner_device_grants_status_idx", "status", "expires_at"),
    )


class MinerOauthCode(Base):
    """One-time OAuth authorization code that exchanges for a session token."""

    __tablename__ = "miner_oauth_codes"

    code_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    session_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["grant_id"],
            ["miner_device_grants.grant_id"],
            ondelete="CASCADE",
            name="miner_oauth_codes_grant_id_fkey",
        ),
        ForeignKeyConstraint(
            ["session_id"],
            ["miner_sessions.session_id"],
            ondelete="CASCADE",
            name="miner_oauth_codes_session_id_fkey",
        ),
        CheckConstraint(
            "length(code_hash) = 64",
            name="miner_oauth_codes_hash_len",
        ),
    )


class MinerLoginNonce(Base):
    """Replay log for signed miner login approvals."""

    __tablename__ = "miner_login_nonces"

    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class ConfirmationBundleSettingsRevision(Base):
    """Append-only global policy for the bounded v9 confirmation lane."""

    __tablename__ = "confirmation_bundle_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="confirmation_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64", name="confirmation_settings_checksum_check"
        ),
        CheckConstraint(
            "parent_revision >= 0", name="confirmation_settings_parent_check"
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="confirmation_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="confirmation_settings_actor_check",
        ),
        Index(
            "confirmation_settings_scope_revision_idx",
            "scope",
            "revision",
            unique=True,
        ),
        UniqueConstraint(
            "scope", "parent_revision", name="confirmation_settings_parent_key"
        ),
        UniqueConstraint(
            "revision", "checksum", name="confirmation_settings_revision_checksum_key"
        ),
    )


class ConfirmationRetestAuthorization(Base):
    """Append-only operator authority for one new immutable bundle generation."""

    __tablename__ = "confirmation_retest_authorizations"

    authorization_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    source_bundle_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_revision: Mapped[str] = mapped_column(Text, nullable=False)
    profile_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    from_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    authorized_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_retest_source_bundle_fkey",
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64", name="confirmation_retest_sha_check"
        ),
        CheckConstraint("bench_version >= 9", name="confirmation_retest_version_check"),
        CheckConstraint(
            "length(profile_revision) BETWEEN 1 AND 128",
            name="confirmation_retest_profile_revision_check",
        ),
        CheckConstraint(
            "length(profile_checksum) = 64",
            name="confirmation_retest_profile_checksum_check",
        ),
        CheckConstraint(
            "from_generation >= 0 AND authorized_generation = from_generation + 1",
            name="confirmation_retest_generation_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="confirmation_retest_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="confirmation_retest_actor_check",
        ),
        UniqueConstraint(
            "artifact_sha256",
            "bench_version",
            "profile_revision",
            "profile_checksum",
            "authorized_generation",
            name="confirmation_retest_generation_key",
        ),
        UniqueConstraint(
            "authorization_id",
            "artifact_sha256",
            "bench_version",
            "profile_revision",
            "profile_checksum",
            "authorized_generation",
            name="confirmation_retest_bundle_fkey_target",
        ),
    )


class ConfirmationBundle(Base):
    """One digest/profile/generation-deduplicated expensive v9 bundle."""

    __tablename__ = "confirmation_bundles"

    bundle_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_revision: Mapped[str] = mapped_column(Text, nullable=False)
    profile_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    retest_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retest_authorization_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    generation_reason: Mapped[str] = mapped_column(
        Text, nullable=False, default="initial"
    )
    source_bundle_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_checksum: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    qualification_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    completion_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    completion_ticket_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    evidence_root: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    evidence_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    reporter_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    bundle_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["settings_revision", "settings_checksum"],
            [
                "confirmation_bundle_settings_revisions.revision",
                "confirmation_bundle_settings_revisions.checksum",
            ],
            name="confirmation_bundles_settings_fkey",
        ),
        ForeignKeyConstraint(
            ["completion_ticket_id", "bundle_id"],
            [
                "confirmation_bundle_tickets.ticket_id",
                "confirmation_bundle_tickets.bundle_id",
            ],
            name="confirmation_bundles_completion_ticket_fkey",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            [
                "retest_authorization_id",
                "artifact_sha256",
                "bench_version",
                "profile_revision",
                "profile_checksum",
                "retest_generation",
            ],
            [
                "confirmation_retest_authorizations.authorization_id",
                "confirmation_retest_authorizations.artifact_sha256",
                "confirmation_retest_authorizations.bench_version",
                "confirmation_retest_authorizations.profile_revision",
                "confirmation_retest_authorizations.profile_checksum",
                "confirmation_retest_authorizations.authorized_generation",
            ],
            name="confirmation_bundles_retest_auth_fkey",
        ),
        ForeignKeyConstraint(
            ["source_bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_bundles_source_fkey",
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64", name="confirmation_bundles_sha_check"
        ),
        CheckConstraint(
            "bench_version >= 9", name="confirmation_bundles_version_check"
        ),
        CheckConstraint(
            "length(profile_revision) BETWEEN 1 AND 128",
            name="confirmation_bundles_profile_revision_check",
        ),
        CheckConstraint(
            "length(profile_checksum) = 64",
            name="confirmation_bundles_profile_checksum_check",
        ),
        CheckConstraint(
            "length(settings_checksum) = 64",
            name="confirmation_bundles_settings_checksum_check",
        ),
        CheckConstraint(
            "(generation_reason = 'initial' AND retest_generation = 0 "
            "AND retest_authorization_id IS NULL AND source_bundle_id IS NULL) OR "
            "(generation_reason = 'operator_retest' AND retest_generation > 0 "
            "AND retest_authorization_id IS NOT NULL "
            "AND source_bundle_id IS NOT NULL) OR "
            "(generation_reason = 'settings_supersession' "
            "AND retest_generation > 0 AND retest_authorization_id IS NULL "
            "AND source_bundle_id IS NOT NULL)",
            name="confirmation_bundles_generation_auth_check",
        ),
        CheckConstraint(
            "state IN ('blocked_budget', 'pending', 'leased', 'failed', "
            "'completed', 'superseded')",
            name="confirmation_bundles_state_check",
        ),
        CheckConstraint(
            "(state NOT IN ('completed', 'superseded') "
            "AND qualification_status IS NULL AND completion_mode IS NULL "
            "AND completion_ticket_id IS NULL AND evidence_root IS NULL "
            "AND evidence_sha256 IS NULL AND reporter_hotkey IS NULL "
            "AND bundle_signature IS NULL AND verified_at IS NULL "
            "AND completed_at IS NULL) OR "
            "(state IN ('completed', 'superseded') "
            "AND qualification_status IN ('qualified', 'unqualified') "
            "AND completion_mode IN ('shadow', 'enforce') "
            "AND completion_ticket_id IS NOT NULL AND evidence_root IS NOT NULL "
            "AND length(evidence_sha256) = 64 "
            "AND length(trim(reporter_hotkey)) > 0 "
            "AND length(bundle_signature) BETWEEN 2 AND 512 "
            "AND verified_at IS NOT NULL AND completed_at IS NOT NULL) OR "
            "(state = 'superseded' AND qualification_status IS NULL "
            "AND completion_mode IS NULL AND completion_ticket_id IS NULL "
            "AND evidence_root IS NULL AND evidence_sha256 IS NULL "
            "AND reporter_hotkey IS NULL AND bundle_signature IS NULL "
            "AND verified_at IS NULL AND completed_at IS NULL)",
            name="confirmation_bundles_completion_check",
        ),
        UniqueConstraint(
            "artifact_sha256",
            "bench_version",
            "profile_revision",
            "profile_checksum",
            "retest_generation",
            name="confirmation_bundles_identity_key",
        ),
        UniqueConstraint(
            "retest_authorization_id", name="confirmation_bundles_retest_auth_key"
        ),
        UniqueConstraint("source_bundle_id", name="confirmation_bundles_source_key"),
        Index("confirmation_bundles_state_created_idx", "state", "created_at"),
    )


class ConfirmationBundleSubject(Base):
    """Per-agent base/full contract state, separate from shared evidence."""

    __tablename__ = "confirmation_bundle_subjects"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bundle_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    result_status: Mapped[str] = mapped_column(
        Text, nullable=False, default="base_only"
    )
    base_evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    base_quality_micros: Mapped[int] = mapped_column(Integer, nullable=False)
    base_stderr_micros: Mapped[int] = mapped_column(Integer, nullable=False)
    base_model_factor_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    base_tool_factor_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    full_quality_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    full_stderr_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    semantic_factor_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    applied_factor_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    full_effective_micros: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "agent_id", "bench_version", name="confirmation_bundle_subjects_pkey"
        ),
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="confirmation_subjects_agent_fkey",
        ),
        ForeignKeyConstraint(
            ["bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_subjects_bundle_fkey",
        ),
        CheckConstraint(
            "bench_version >= 9", name="confirmation_subjects_version_check"
        ),
        CheckConstraint(
            "length(artifact_sha256) = 64", name="confirmation_subjects_sha_check"
        ),
        CheckConstraint(
            "length(base_evidence_sha256) = 64",
            name="confirmation_subjects_base_evidence_sha_check",
        ),
        CheckConstraint(
            "base_quality_micros BETWEEN 0 AND 1000000 "
            "AND base_stderr_micros BETWEEN 0 AND 1000000",
            name="confirmation_subjects_base_score_check",
        ),
        CheckConstraint(
            "base_model_factor_bps IN (0, 10000) "
            "AND base_tool_factor_bps IN (0, 10000)",
            name="confirmation_subjects_base_factor_check",
        ),
        CheckConstraint(
            "(full_quality_micros IS NULL AND full_stderr_micros IS NULL "
            "AND semantic_factor_bps IS NULL AND applied_factor_bps IS NULL "
            "AND full_effective_micros IS NULL) OR "
            "(full_quality_micros BETWEEN 0 AND 1000000 "
            "AND full_stderr_micros BETWEEN 0 AND 1000000 "
            "AND semantic_factor_bps IN (0, 10000) "
            "AND applied_factor_bps IN (0, 10000) "
            "AND full_effective_micros BETWEEN 0 AND 1000000)",
            name="confirmation_subjects_full_projection_check",
        ),
        CheckConstraint(
            "(result_status = 'base_only' AND bundle_id IS NULL "
            "AND full_quality_micros IS NULL) OR "
            "(result_status = 'provisional' AND bundle_id IS NOT NULL) OR "
            "(result_status = 'full_confirmed' AND bundle_id IS NOT NULL "
            "AND full_quality_micros IS NOT NULL)",
            name="confirmation_subjects_status_bundle_check",
        ),
        Index("confirmation_subjects_bundle_idx", "bundle_id"),
        Index("confirmation_subjects_status_idx", "result_status"),
    )


class ConfirmationBundleTicket(Base):
    """Append-only four-hour lease attempt for one confirmation bundle."""

    __tablename__ = "confirmation_bundle_tickets"

    ticket_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    bundle_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="issued")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    deadline: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_class: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Signed, allowlisted diagnostic class behind :attr:`failure_reason`.

    ``failure_reason`` is a four-value protocol class chosen to drive reissue
    policy; it cannot distinguish a sandbox OOM from an evidence-schema break.
    This is the smallest thing that localizes that boundary fleet-wide without
    becoming an error-string channel, and it is bound into the reporter's
    signature. Optional: a reporter predating the contract sends neither field.
    """

    failure_stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Last progress stage the slot published before it broke, or ``unknown``."""

    failure_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Bounded HTTP status behind a scorer-forwarded :attr:`failure_class`.

    Only the scorer's own ``longmem_*`` classes have one, and only some of
    those: ``0`` means the boundary broke before a status existed. Null means
    the reporter sent no status at all -- an older reporter, or a class derived
    from the reporter's exception type, which has no status behind it. The two
    are deliberately distinguishable: ``0`` is a measurement, null is silence.
    """

    failed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    prepare_rejection: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Allowlisted Go→Python ``/prepare-report`` rejection.

    Distinct from :attr:`failure_class`, which is bound into the reporter
    fail-job signature after the validator already treated the 409 as
    ``platform`` / ``finalizing``. Null for historical rows and for tickets
    whose prepare convert/rebuild never ran or succeeded.
    """

    prepare_rejected_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_tickets_bundle_fkey",
        ),
        CheckConstraint(
            "status IN ('issued', 'scored', 'expired')",
            name="confirmation_tickets_status_check",
        ),
        CheckConstraint("attempt > 0", name="confirmation_tickets_attempt_check"),
        CheckConstraint(
            "deadline > issued_at", name="confirmation_tickets_deadline_check"
        ),
        CheckConstraint(
            "(status = 'expired') OR (failure_reason IS NULL AND failed_at IS NULL)",
            name="confirmation_tickets_failure_state_check",
        ),
        CheckConstraint(
            "(failure_reason IS NULL) = (failed_at IS NULL)",
            name="confirmation_tickets_failure_pair_check",
        ),
        CheckConstraint(
            "(failure_class IS NULL) = (failure_stage IS NULL)",
            name="confirmation_tickets_failure_diagnostic_pair_check",
        ),
        CheckConstraint(
            "failure_class IS NULL OR failure_reason IS NOT NULL",
            name="confirmation_tickets_failure_diagnostic_requires_reason_check",
        ),
        CheckConstraint(
            "failure_class IS NULL OR failure_class IN ("
            "'sandbox_oom', 'lease_revoked', 'validator_infrastructure', "
            "'platform_infrastructure', 'dittobench', 'platform', 'validator', "
            "'evidence_schema', 'timeout', 'transport', 'unclassified', "
            "'longmem_run_http_status', 'longmem_run_malformed_json', "
            "'longmem_run_missing_final_text', 'longmem_run_request', "
            "'longmem_run_response_read', 'longmem_run_response_too_large', "
            "'longmem_run_tool_endpoint', 'longmem_seed_http_status', "
            "'longmem_seed_incomplete_ack', 'longmem_seed_malformed_json', "
            "'longmem_seed_request', 'longmem_seed_response_read', "
            "'longmem_seed_response_too_large', "
            "'longmem_exec_ablation_dataset', 'longmem_exec_broker_session', "
            "'longmem_exec_dimension_execution', 'longmem_exec_embedding_phase', "
            "'longmem_exec_execution', 'longmem_exec_harness_health', "
            "'longmem_exec_installation_validation', 'longmem_exec_longmem_dataset', "
            "'longmem_exec_provider_capabilities', 'longmem_exec_provider_session', "
            "'longmem_exec_runtime_acquire', 'longmem_exec_runtime_close', "
            "'longmem_exec_runtime_material', 'longmem_exec_runtime_validation', "
            "'longmem_exec_sandbox_availability', 'longmem_exec_sandbox_start', "
            "'longmem_exec_sandbox_stop', 'longmem_exec_screened_image', "
            "'longmem_exec_source_validation', "
            "'longmem_dim_ablation_construct', "
            "'longmem_dim_ablation_coordinate', "
            "'longmem_dim_ablation_evaluate', 'longmem_dim_ablation_marshal', "
            "'longmem_dim_ablation_responder', "
            "'longmem_dim_ablation_upstream', 'longmem_dim_budget_unfundable', "
            "'longmem_dim_deadline_missing', 'longmem_dim_longmem_digest', "
            "'longmem_dim_longmem_execute', 'longmem_dim_longmem_marshal', "
            "'longmem_dim_longmem_validate', 'longmem_dim_mode_inactive', "
            "'longmem_dim_wire_digest', 'longmem_eval_accounting_final', "
            "'longmem_eval_accounting_final_cost_source', "
            "'longmem_eval_accounting_final_fallback_used', "
            "'longmem_eval_accounting_final_identity_drift', "
            "'longmem_eval_accounting_final_mixed_zero_lanes', "
            "'longmem_eval_accounting_final_provider_evidence', "
            "'longmem_eval_accounting_final_request_free_accounting', "
            "'longmem_eval_accounting_initial', "
            "'longmem_eval_accounting_initial_cost_source', "
            "'longmem_eval_accounting_initial_fallback_used', "
            "'longmem_eval_accounting_initial_identity_drift', "
            "'longmem_eval_accounting_initial_lane_coverage', "
            "'longmem_eval_accounting_initial_meter_unavailable', "
            "'longmem_eval_accounting_initial_nonzero_start', "
            "'longmem_eval_accounting_initial_provider_evidence', "
            "'longmem_eval_accounting_initial_request_free_accounting', "
            "'longmem_eval_accounting_judge', "
            "'longmem_eval_accounting_judge_cost_source', "
            "'longmem_eval_accounting_judge_fallback_used', "
            "'longmem_eval_accounting_judge_identity_drift', "
            "'longmem_eval_accounting_judge_lane_coverage', "
            "'longmem_eval_accounting_judge_meter_unavailable', "
            "'longmem_eval_accounting_judge_provider_evidence', "
            "'longmem_eval_accounting_judge_receipt_changed', "
            "'longmem_eval_accounting_judge_receipt_uncommitted', "
            "'longmem_eval_accounting_judge_regressed', "
            "'longmem_eval_accounting_judge_request_free_accounting', "
            "'longmem_eval_accounting_run', "
            "'longmem_eval_accounting_run_cost_source', "
            "'longmem_eval_accounting_run_fallback_used', "
            "'longmem_eval_accounting_run_identity_drift', "
            "'longmem_eval_accounting_run_lane_coverage', "
            "'longmem_eval_accounting_run_meter_unavailable', "
            "'longmem_eval_accounting_run_provider_evidence', "
            "'longmem_eval_accounting_run_receipt_changed', "
            "'longmem_eval_accounting_run_receipt_uncommitted', "
            "'longmem_eval_accounting_run_regressed', "
            "'longmem_eval_accounting_run_request_free_accounting', "
            "'longmem_eval_accounting_seed', "
            "'longmem_eval_accounting_seed_cost_source', "
            "'longmem_eval_accounting_seed_fallback_used', "
            "'longmem_eval_accounting_seed_identity_drift', "
            "'longmem_eval_accounting_seed_lane_coverage', "
            "'longmem_eval_accounting_seed_meter_unavailable', "
            "'longmem_eval_accounting_seed_provider_evidence', "
            "'longmem_eval_accounting_seed_receipt_changed', "
            "'longmem_eval_accounting_seed_receipt_uncommitted', "
            "'longmem_eval_accounting_seed_regressed', "
            "'longmem_eval_accounting_seed_request_free_accounting', "
            "'longmem_eval_aggregate', 'longmem_eval_dataset', "
            "'longmem_eval_evidence', 'longmem_eval_judge_budget', "
            "'longmem_eval_judge_opaque', 'longmem_eval_projection', "
            "'longmem_eval_reader_budget', 'longmem_eval_run_opaque', "
            "'longmem_eval_run_unreceipted', 'longmem_eval_seed_incomplete', "
            "'longmem_eval_seed_opaque', 'longmem_eval_setup', "
            "'longmem_eval_time_budget')",
            name="confirmation_tickets_failure_class_check",
        ),
        CheckConstraint(
            "failure_status IS NULL OR "
            "(failure_class IS NOT NULL AND failure_status BETWEEN 0 AND 599)",
            name="confirmation_tickets_failure_status_check",
        ),
        CheckConstraint(
            "failure_stage IS NULL OR failure_stage IN ("
            "'preparing', 'running_confirmation', 'finalizing', "
            "'submitting_result', 'failed_retrying', 'unknown')",
            name="confirmation_tickets_failure_stage_check",
        ),
        CheckConstraint(
            "(prepare_rejection IS NULL) = (prepare_rejected_at IS NULL)",
            name="confirmation_tickets_prepare_rejection_pair_check",
        ),
        CheckConstraint(
            "prepare_rejection IS NULL OR prepare_rejection IN ("
            "'go_evidence_digest_mismatch', 'go_evidence_fields_drifted', "
            "'unsupported_ablation_status', 'unsupported_ablation_contract', "
            "'ablation_profile_drift', 'ablation_accounting', "
            "'ablation_digest_mismatch', 'longmem_profile_drift', "
            "'longmem_accounting', 'longmem_digest_mismatch', "
            "'longmem_latency_drift', 'unsupported_bench_version', "
            "'confirmation_wire', 'confirmation_evidence', 'unclassified')",
            name="confirmation_tickets_prepare_rejection_check",
        ),
        UniqueConstraint(
            "bundle_id", "attempt", name="confirmation_tickets_attempt_key"
        ),
        UniqueConstraint(
            "ticket_id", "bundle_id", name="confirmation_tickets_id_bundle_key"
        ),
        Index(
            "confirmation_tickets_one_live_bundle_idx",
            "bundle_id",
            unique=True,
            postgresql_where=text("status = 'issued'"),
        ),
        Index(
            "confirmation_tickets_open_deadline_idx",
            "deadline",
            postgresql_where=text("status = 'issued'"),
        ),
    )


class ConfirmationInferenceGrant(Base):
    """One purpose-bound provider capability for a confirmation ticket.

    Confirmation deliberately has its own ledger instead of weakening the hot
    ordinary ``inference_grants`` table with nullable foreign keys.  The lane is
    part of the durable identity: a reader bearer can never authorize the
    official judge or the embedding service.
    """

    __tablename__ = "confirmation_inference_grants"

    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    ticket_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bundle_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    lane: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    bearer_digest: Mapped[str] = mapped_column(Text, nullable=False)
    broker_public_key: Mapped[str] = mapped_column(Text, nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    route_provider: Mapped[str] = mapped_column(Text, nullable=False)
    receipt_provider: Mapped[str] = mapped_column(Text, nullable=False)
    profile_revision: Mapped[str] = mapped_column(Text, nullable=False)
    request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_budget_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    active_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "bundle_id"],
            [
                "confirmation_bundle_tickets.ticket_id",
                "confirmation_bundle_tickets.bundle_id",
            ],
            ondelete="CASCADE",
            name="confirmation_inference_grants_ticket_fkey",
        ),
        UniqueConstraint(
            "ticket_id", "lane", name="confirmation_inference_grants_ticket_lane_key"
        ),
        CheckConstraint(
            "lane IN ('reader', 'judge', 'embedding')",
            name="confirmation_inference_grants_lane_check",
        ),
        CheckConstraint(
            "status IN ('active', 'revoked', 'exhausted')",
            name="confirmation_inference_grants_status_check",
        ),
        CheckConstraint(
            "request_budget > 0 AND token_budget > 0 AND cost_budget_microusd > 0",
            name="confirmation_inference_grants_budget_check",
        ),
        CheckConstraint(
            "request_count >= 0 AND prompt_tokens >= 0 "
            "AND completion_tokens >= 0 AND cost_microusd >= 0 "
            "AND active_requests >= 0",
            name="confirmation_inference_grants_accounting_check",
        ),
        CheckConstraint(
            "generation > 0", name="confirmation_inference_grants_generation_check"
        ),
        Index("confirmation_inference_grants_expiry_idx", "expires_at"),
    )


class ConfirmationInferenceRequest(Base):
    """Replay-safe accounting for one confirmation provider request."""

    __tablename__ = "confirmation_inference_requests"

    grant_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="started")
    model: Mapped[str] = mapped_column(Text, nullable=False)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_chargeable_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    upstream_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # Why a failed call failed, as the relay observed it. Before these existed
    # a failed row carried only status='failed', so every confirmation provider
    # failure looked identical off-host -- 11 reader failures over seven days
    # with no status, no attempt count, and no way to tell a 5xx from a reset.
    # That fact decides whether a retry is safe and useful, so it is recorded
    # where an operator can read it. upstream_attempts is written on every
    # settled call (the grant retry budget sums it, so a call that succeeded
    # only after retrying must still show those retries); the other three are
    # null on a completed call. All four are null on rows written before they
    # existed; a consumer must not require them.
    failure_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Bounded reason (see the CHECK) the relay's provider call failed."""
    upstream_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Final upstream HTTP status, when a response arrived at all."""
    upstream_error_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """``error.code`` from an OpenRouter in-body failure (a 200 carrying only an
    error object); distinguishes a 502 inside a 200 from a 429 inside a 200."""
    upstream_attempts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """Upstream dispatches the relay made, including any it retried."""
    receipt_free: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    """Whether the failure provably left no provider receipt, i.e. retry-safe.

    True only on positive evidence: a dial failure, or a gateway envelope
    proving no endpoint was selected. A timeout is NULL, not true -- it may
    have reached the gateway and been billed.
    """

    __table_args__ = (
        PrimaryKeyConstraint("grant_id", "nonce"),
        ForeignKeyConstraint(
            ["grant_id"],
            ["confirmation_inference_grants.grant_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('started', 'completed', 'failed', 'canceled')",
            name="confirmation_inference_requests_status_check",
        ),
        CheckConstraint(
            "generation > 0 AND reserved_tokens > 0 "
            "AND max_chargeable_tokens >= reserved_tokens",
            name="confirmation_inference_requests_reservation_check",
        ),
        CheckConstraint(
            "prompt_tokens >= 0 AND completion_tokens >= 0 AND cost_microusd >= 0",
            name="confirmation_inference_requests_accounting_check",
        ),
        CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN ("
            "'identity_mismatch', 'receipt_invalid', 'response_invalid', "
            "'response_too_large', 'settle_rejected', 'transport_error', "
            "'transport_timeout', "
            "'upstream_backpressure', 'upstream_status', 'upstream_error_envelope')",
            name="confirmation_inference_requests_failure_kind_check",
        ),
        CheckConstraint(
            "(upstream_http_status IS NULL "
            "OR upstream_http_status BETWEEN 100 AND 599) "
            "AND (upstream_attempts IS NULL OR upstream_attempts BETWEEN 0 AND 16)",
            name="confirmation_inference_requests_failure_detail_check",
        ),
        CheckConstraint(
            "upstream_error_code IS NULL OR upstream_error_code BETWEEN 400 AND 599",
            name="confirmation_inference_requests_error_code_check",
        ),
        Index("confirmation_inference_requests_started_idx", "started_at"),
    )


class ConfirmationDimensionEvidence(Base):
    """Immutable typed evidence envelope for one shared bundle dimension."""

    __tablename__ = "confirmation_dimension_evidence"

    bundle_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    dimension: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider_cost_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    latency_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "bundle_id", "dimension", name="confirmation_dimension_evidence_pkey"
        ),
        ForeignKeyConstraint(
            ["bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_evidence_bundle_fkey",
        ),
        CheckConstraint(
            "dimension IN ('longmemeval', 'inference_ablation', 'embedding_ablation')",
            name="confirmation_evidence_dimension_check",
        ),
        CheckConstraint(
            "status IN ('completed', 'not_run', 'unavailable')",
            name="confirmation_evidence_status_check",
        ),
        CheckConstraint(
            "request_count >= 0 AND input_tokens >= 0 AND output_tokens >= 0 "
            "AND provider_cost_microusd >= 0 AND latency_ms >= 0",
            name="confirmation_evidence_nonnegative_check",
        ),
        CheckConstraint(
            "(dimension = 'longmemeval' AND status = 'completed' "
            "AND synthetic = false) OR "
            "(dimension IN ('inference_ablation', 'embedding_ablation') "
            "AND synthetic = true AND request_count = 0 AND input_tokens = 0 "
            "AND output_tokens = 0 AND provider_cost_microusd = 0)",
            name="confirmation_evidence_synthetic_cost_check",
        ),
        CheckConstraint(
            "length(evidence_sha256) = 64",
            name="confirmation_evidence_sha_check",
        ),
    )


class ConfirmationBudgetDay(Base):
    """CAS-serialized accounting for new issuance on one UTC day."""

    __tablename__ = "confirmation_budget_days"

    utc_day: Mapped[date] = mapped_column(Date, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    issued_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    outstanding_reserved_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    settled_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "revision >= 0 AND issued_attempts >= 0 "
            "AND outstanding_reserved_microusd >= 0 AND settled_microusd >= 0",
            name="confirmation_budget_nonnegative_check",
        ),
    )


class ConfirmationBudgetReservation(Base):
    """One immutable issuance charge, settled against its original UTC day."""

    __tablename__ = "confirmation_budget_reservations"

    reservation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    bundle_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    utc_day: Mapped[date] = mapped_column(Date, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, default="reserved")
    actual_microusd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    failed_attempt: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["bundle_id"],
            ["confirmation_bundles.bundle_id"],
            name="confirmation_reservations_bundle_fkey",
        ),
        ForeignKeyConstraint(
            ["utc_day"],
            ["confirmation_budget_days.utc_day"],
            name="confirmation_reservations_day_fkey",
        ),
        ForeignKeyConstraint(
            ["settings_revision"],
            ["confirmation_bundle_settings_revisions.revision"],
            name="confirmation_reservations_settings_fkey",
        ),
        CheckConstraint(
            "attempt > 0 AND reserved_microusd > 0",
            name="confirmation_reservations_positive_check",
        ),
        CheckConstraint(
            "state IN ('reserved', 'settled')",
            name="confirmation_reservations_state_check",
        ),
        CheckConstraint(
            "(state = 'reserved' AND actual_microusd IS NULL "
            "AND failed_attempt IS NULL AND settled_at IS NULL) OR "
            "(state = 'settled' AND actual_microusd >= 0 "
            "AND failed_attempt IS NOT NULL AND settled_at IS NOT NULL)",
            name="confirmation_reservations_settlement_check",
        ),
        UniqueConstraint(
            "bundle_id", "attempt", name="confirmation_reservations_attempt_key"
        ),
        Index(
            "confirmation_reservations_one_open_bundle_idx",
            "bundle_id",
            unique=True,
            postgresql_where=text("state = 'reserved'"),
        ),
        Index("confirmation_reservations_day_idx", "utc_day"),
    )


class ValidatorNameCache(Base):
    """Last successful public validator metadata fetched by Platform."""

    __tablename__ = "validator_name_cache"

    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    stake_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    refreshed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "display_name IS NULL OR length(display_name) BETWEEN 1 AND 80",
            name="validator_name_cache_display_name_check",
        ),
        CheckConstraint(
            "stake_weight IS NULL OR stake_weight >= 0",
            name="validator_name_cache_stake_weight_check",
        ),
    )


class ValidatorReceiptDiagnostic(Base):
    """Latest authenticated relay observation per subnet and validator."""

    __tablename__ = "validator_receipt_diagnostics"
    netuid: Mapped[int] = mapped_column(Integer, primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    signed_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    report: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)


class ConversationAssessment(Base):
    __tablename__ = "conversation_assessments"

    assessment_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    artifact_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    instrument: Mapped[str] = mapped_column(Text, nullable=False)
    seed: Mapped[str] = mapped_column(Text, nullable=False)
    lease_token: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    base_quality_micros: Mapped[int] = mapped_column(Integer, nullable=False)
    reserved_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    report: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)
    worker_hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_of: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    repeat_index: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default="0", default=0
    )
    """0 is the canonical assessment; 1..N are fresh-seed shadow repeats."""
    retry_authorization: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"]),
        ForeignKeyConstraint(
            ["retry_of"],
            ["conversation_assessments.assessment_id"],
            name="conversation_retry_parent",
        ),
        UniqueConstraint("retry_of", name="conversation_one_manual_retry"),
        Index("conversation_created_at", "created_at"),
        CheckConstraint(
            "repeat_index >= 0 AND repeat_index <= 8",
            name="conversation_repeat_index_range",
        ),
        Index(
            "conversation_assessment_identity",
            "agent_id",
            "artifact_sha256",
            "bench_version",
            "instrument",
            "repeat_index",
            unique=True,
            postgresql_where=text("retry_of IS NULL"),
            sqlite_where=text("retry_of IS NULL"),
        ),
        CheckConstraint(
            "retry_of IS NULL OR "
            "(retry_of <> assessment_id AND retry_authorization IS NULL)",
            name="conversation_retry_lineage",
        ),
        CheckConstraint(
            "base_quality_micros BETWEEN 0 AND 1000000",
            name="conversation_base_quality",
        ),
        CheckConstraint(
            # Legacy $30 v1 hold, or the $1 hold from 2026-11-08.
            "reserved_microusd IN (30000000, 1000000)",
            name="conversation_reserved_cost",
        ),
        CheckConstraint("bench_version >= 9", name="conversation_bench_version"),
    )


class ConversationSettingsRevision(Base):
    __tablename__ = "conversation_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class AdminActivity(Base):
    """Durable intent, committed before an authenticated administrative write."""

    __tablename__ = "admin_activity"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    action: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(Text)
    actor: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(_JSON_VARIANT)
    source: Mapped[str] = mapped_column(Text)
    __table_args__ = (Index("admin_activity_recorded_idx", "recorded_at", "id"),)


class AdminActivityOutcome(Base):
    """Append-only completion; absence means outcome unknown, never success."""

    __tablename__ = "admin_activity_outcomes"
    activity_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    status: Mapped[str] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(["activity_id"], ["admin_activity.id"]),
        CheckConstraint(
            "status IN ('succeeded', 'failed', 'recorded')",
            name="admin_activity_outcome_status",
        ),
    )


class TreasuryVerifiedReceipt(Base):
    """Private append-only canonical chain proofs; no signed extrinsics/credentials."""

    __tablename__ = "treasury_verified_receipts"
    receipt_id: Mapped[str] = mapped_column(Text, primary_key=True)
    request_digest: Mapped[str] = mapped_column(Text, nullable=False)
    stage: Mapped[str] = mapped_column(Text, nullable=False)
    parent_receipt_id: Mapped[str | None] = mapped_column(Text)
    epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_digest: Mapped[str] = mapped_column(Text, nullable=False)
    collector_policy_digest: Mapped[str] = mapped_column(Text, nullable=False)
    bucket_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_block: Mapped[int | None] = mapped_column(BigInteger)
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    event_index: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_atomic: Mapped[int] = mapped_column(BigInteger, nullable=False)
    proof: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    published: Mapped[bool] = mapped_column(Boolean, nullable=False)
    public_event_id: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["parent_receipt_id"], ["treasury_verified_receipts.receipt_id"]
        ),
        ForeignKeyConstraint(
            ["settings_revision"], ["treasury_settings_revisions.revision"]
        ),
        ForeignKeyConstraint(["public_event_id"], ["treasury_public_events.id"]),
        UniqueConstraint(
            "block_hash",
            "extrinsic_index",
            "event_index",
            name="treasury_verified_chain_effect",
        ),
        CheckConstraint(
            "stage IN ('service_distribution', 'vendor_payment')",
            name="treasury_verified_stage",
        ),
        CheckConstraint(
            (
                "amount_atomic > 0 AND epoch_index >= 0 AND (source_block IS "
                "NULL OR source_block > 0) AND extrinsic_index >= 0 AND "
                "event_index >= 0"
            ),
            name="treasury_verified_bounds",
        ),
        CheckConstraint(
            "published = (public_event_id IS NOT NULL)",
            name="treasury_verified_publication",
        ),
        CheckConstraint(
            (
                "(stage = 'service_distribution' AND parent_receipt_id IS "
                "NULL AND source_block IS NOT NULL) OR (stage = "
                "'vendor_payment' AND ((parent_receipt_id IS NULL AND "
                "source_block IS NULL) OR (parent_receipt_id IS NOT NULL AND "
                "source_block IS NOT NULL)))"
            ),
            name="treasury_verified_parent",
        ),
        Index(
            "treasury_verified_distribution_source",
            "epoch_index",
            "source_block",
            "bucket_id",
            postgresql_where=text("stage = 'service_distribution'"),
        ),
    )


class TreasuryLedgerSample(Base):
    """One per-epoch reading of the Gamma collector from finalized chain state.

    Append-only and public: every column is a public chain value read at
    ``block_hash``, so any sample can be re-derived from an archive node. The
    gap between what the collector earned and how its balance moved is what a
    verified treasury receipt must explain.
    """

    __tablename__ = "treasury_ledger_samples"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    block_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    sampled_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    collector_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    collector_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    collector_uid: Mapped[int | None] = mapped_column(Integer)
    collector_incentive: Mapped[float | None] = mapped_column(Float)
    collector_emission_rao: Mapped[int | None] = mapped_column(BigInteger)
    collector_total_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    collector_locked_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    collector_available_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    collector_lock_perpetual: Mapped[bool | None] = mapped_column(Boolean)
    owner_hotkey: Mapped[str | None] = mapped_column(Text)
    owner_conviction_rao: Mapped[int | None] = mapped_column(BigInteger)
    most_convicted_hotkey: Mapped[str | None] = mapped_column(Text)
    holdings: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    __table_args__ = (
        UniqueConstraint(
            "netuid", "epoch_index", name="treasury_ledger_samples_netuid_epoch"
        ),
        CheckConstraint(
            "collector_total_rao >= 0 AND collector_locked_rao >= 0 "
            "AND collector_available_rao >= 0",
            name="treasury_ledger_samples_nonnegative",
        ),
    )


class TreasuryPublicEvent(Base):
    """Public, append-only projection of independently verified treasury receipts.

    A payment can have a finalized and a reconciled event. No credentials,
    GM account identifiers, private billing rows, or free-form payloads belong
    in this table. Producers must verify the chain receipt before insertion.
    """

    __tablename__ = "treasury_public_events"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    payment_id: Mapped[str] = mapped_column(Text, nullable=False)
    bucket_id: Mapped[str | None] = mapped_column(Text)
    policy_digest: Mapped[str | None] = mapped_column(Text)
    epoch_index: Mapped[int | None] = mapped_column(BigInteger)
    event_kind: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    finalized_event_id: Mapped[int | None] = mapped_column(BigInteger)
    event_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    burn_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    burn_share_micros: Mapped[int] = mapped_column(Integer, nullable=False)
    denominator: Mapped[str] = mapped_column(Text, nullable=False)
    maintenance_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    gm_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    allocation_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    allocated_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    route: Mapped[str] = mapped_column(Text, nullable=False)
    deposit_asset: Mapped[str] = mapped_column(Text, nullable=False)
    deposit_amount_atomic: Mapped[int] = mapped_column(BigInteger, nullable=False)
    credited_usd_nano: Mapped[int | None] = mapped_column(BigInteger)
    bounty_award_id: Mapped[str | None] = mapped_column(Text)
    accepted_work_ref: Mapped[str | None] = mapped_column(Text)
    public_sender: Mapped[str] = mapped_column(Text, nullable=False)
    public_recipient: Mapped[str] = mapped_column(Text, nullable=False)
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    event_index: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_provenance: Mapped[str] = mapped_column(Text, nullable=False)
    actor_public_id: Mapped[str] = mapped_column(Text, nullable=False)
    verification_source: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["finalized_event_id"], ["treasury_public_events.id"]),
        UniqueConstraint("payment_id", "state", name="treasury_public_payment_state"),
        UniqueConstraint(
            "block_hash",
            "extrinsic_index",
            "event_index",
            "state",
            name="treasury_public_chain_event_state",
        ),
        CheckConstraint(
            "(event_kind IN ('service_distribution', 'vendor_payment') "
            "AND state = 'chain_finalized' AND finalized_event_id IS "
            "NULL AND credited_usd_nano IS NULL AND bounty_award_id IS "
            "NULL AND accepted_work_ref IS NULL) OR (event_kind = "
            "'gm_token_deposit' AND state = 'chain_finalized' AND "
            "finalized_event_id IS NULL AND credited_usd_nano IS NULL "
            "AND bounty_award_id IS NULL AND accepted_work_ref IS NULL) "
            "OR (event_kind = 'gm_credit_purchase' AND state = "
            "'reconciled' AND finalized_event_id IS NOT NULL AND "
            "credited_usd_nano IS NOT NULL AND credited_usd_nano > 0 AND "
            "bounty_award_id IS NULL AND accepted_work_ref IS NULL) OR "
            "(event_kind = 'maintenance_bounty' AND state = "
            "'chain_finalized' AND finalized_event_id IS NULL AND "
            "credited_usd_nano IS NULL AND bounty_award_id IS NOT NULL "
            "AND accepted_work_ref IS NOT NULL AND "
            "length(bounty_award_id) BETWEEN 8 AND 120 AND "
            "length(accepted_work_ref) BETWEEN 8 AND 240)",
            name="treasury_public_kind",
        ),
        CheckConstraint(
            "state IN ('chain_finalized', 'reconciled')", name="treasury_public_state"
        ),
        CheckConstraint(
            (
                "denominator IN ('miner_emission', "
                "'released_miner_emission', 'collector_liquid_emission', "
                "'not_attributed')"
            ),
            name="treasury_public_denominator",
        ),
        CheckConstraint(
            "maintenance_bps BETWEEN 0 AND 10000 AND gm_bps BETWEEN 0 "
            "AND 10000 AND allocation_bps BETWEEN 0 AND 10000 AND "
            "allocated_alpha_rao >= 0 AND ((source_alpha_rao > 0 AND "
            "denominator <> 'not_attributed') OR (event_kind = "
            "'vendor_payment' AND denominator = 'not_attributed' AND "
            "source_alpha_rao = 0 AND allocated_alpha_rao = 0)) AND "
            "burn_revision >= 0 AND burn_share_micros BETWEEN 0 AND "
            "1000000",
            name="treasury_public_allocation",
        ),
        CheckConstraint(
            "event_kind IN ('service_distribution', 'vendor_payment') OR "
            "(event_kind = 'maintenance_bounty' AND allocation_bps = maintenance_bps) "
            "OR (event_kind NOT IN ('service_distribution', "
            "'vendor_payment', 'maintenance_bounty') AND allocation_bps = gm_bps)",
            name="treasury_public_purpose_allocation",
        ),
        CheckConstraint(
            "deposit_amount_atomic > 0 AND "
            "deposit_asset IN ('TAO', 'SN28_ALPHA', 'SN118_ALPHA')",
            name="treasury_public_amounts",
        ),
        CheckConstraint(
            "route IN ('alpha_to_tao', 'alpha_to_gm_alpha', "
            "'alpha_transfer', 'alpha_to_tao_bounty', 'tao_transfer')",
            name="treasury_public_route",
        ),
        CheckConstraint(
            "extrinsic_index >= 0 AND event_index >= 0", name="treasury_public_indexes"
        ),
        CheckConstraint(
            "actor_provenance IN ('treasury_signer', 'gm_reconciler', "
            "'bounty_executor', 'treasury_observer')",
            name="treasury_public_actor_provenance",
        ),
        CheckConstraint(
            "length(actor_public_id) BETWEEN 3 AND 120",
            name="treasury_public_actor_id",
        ),
        CheckConstraint(
            "verification_source IN "
            "('finalized_chain_rpc', 'chain_and_provider_reconciliation')",
            name="treasury_public_verification_source",
        ),
        Index("treasury_public_event_at_idx", "event_at", "id"),
    )


class MinerGithubLinkAttempt(Base):
    """Ephemeral OAuth/PKCE state, never an OAuth access token."""

    __tablename__ = "miner_github_link_attempts"
    attempt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    launch_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    state_hash: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    code_verifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    browser_binding_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    accept_token_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    github_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    github_login: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id"], ["miner_sessions.session_id"], ondelete="SET NULL"
        ),
        CheckConstraint(
            "status IN ('pending','identity_verified','accepted',"
            "'linked','failed','expired')",
            name="status",
        ),
        Index("miner_github_link_attempts_hotkey_idx", "hotkey", "expires_at"),
        Index(
            "miner_github_link_attempts_open_expiry_idx",
            "expires_at",
            postgresql_where=text(
                "status IN ('pending','identity_verified','accepted')"
            ),
        ),
        Index(
            "miner_github_link_attempts_closed_created_idx",
            "created_at",
            postgresql_where=text("status IN ('failed','expired')"),
        ),
    )


class MinerGithubActionNonce(Base):
    __tablename__ = "miner_github_action_nonces"
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    link_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )


class MinerGithubLink(Base):
    """Immutable link proofs; only one-way revocation metadata may change."""

    __tablename__ = "miner_github_links"
    link_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    github_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    github_login: Mapped[str] = mapped_column(Text, nullable=False)
    link_attempt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    nonce: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    linked_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    owner_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    owner_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(
            ["link_attempt_id"], ["miner_github_link_attempts.attempt_id"]
        ),
        ForeignKeyConstraint(["nonce"], ["miner_github_action_nonces.nonce"]),
        CheckConstraint("github_user_id > 0", name="github_id"),
        CheckConstraint("key_kind IN ('hotkey','coldkey')", name="key_kind"),
        Index("miner_github_links_attempt_idx", "link_attempt_id"),
        Index(
            "miner_github_links_active_hotkey_key",
            "hotkey",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index(
            "miner_github_links_active_github_key",
            "github_user_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


class ClaVersion(Base):
    __tablename__ = "cla_versions"
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    effective_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        CheckConstraint("version > 0 AND sha256 ~ '^[0-9a-f]{64}$'", name="identity"),
    )


class MinerGithubOperatorRevocation(Base):
    """Append-only operator recovery audit, separate from miner signatures."""

    __tablename__ = "miner_github_operator_revocations"
    link_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["link_id"], ["miner_github_links.link_id"]),
    )


class ClaSignature(Base):
    __tablename__ = "cla_signatures"
    signature_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    cla_version: Mapped[int] = mapped_column(Integer, nullable=False)
    cla_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), nullable=False, unique=True
    )
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    owner_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    owner_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["cla_version"], ["cla_versions.version"]),
        UniqueConstraint(
            "netuid",
            "hotkey",
            "cla_version",
            name="uq_cla_signatures_hotkey_version",
        ),
        CheckConstraint("cla_sha256 ~ '^[0-9a-f]{64}$'", name="digest"),
    )


class ClaSettingsRevision(Base):
    __tablename__ = "cla_settings_revisions"
    revision: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False
    )
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        CheckConstraint("mode IN ('off','shadow','enforce')", name="mode"),
    )


class ClaShadowUpload(Base):
    """An accepted upload from an unsigned hotkey while the CLA gate is shadow.

    It commits with its paid upload, so it grows no faster than paid agents
    and stops when the gate leaves shadow. Its count is the evidence an
    operator reads before enforcing, so it is kept.
    """

    __tablename__ = "cla_shadow_uploads"
    observation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    cla_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (Index("cla_shadow_uploads_netuid_idx", "netuid"),)


class AgentClaBinding(Base):
    """The exact consent receipt bound to an immutable submitted artifact."""

    __tablename__ = "agent_cla_bindings"
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    signature_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["signature_id"], ["cla_signatures.signature_id"], ondelete="RESTRICT"
        ),
    )


BOUNTY_SLOT_STATUSES = (
    "open",
    "held",
    "claimed",
    "submitted",
    "rework",
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "cancelled",
)
BOUNTY_EVENT_KINDS = (
    "revision_published",
    "round_opened",
    "slot_held",
    "hold_expired",
    "hold_released",
    "slot_claimed",
    "fee_refund_owed",
    "claims_paused",
    "claims_resumed",
    "submitted",
    "withdrawn",
    "deadline_missed",
    "review_overdue",
    "rework_requested",
    "accepted",
    "rejected",
    "reviewer_reassigned",
    "appeal_filed",
    "appeal_upheld",
    "appeal_denied",
    "slot_cancelled",
    "slot_reopened",
    "fee_retained",
    "award_recorded",
    "obligation_approved",
    "transfer_dispatched",
    "transfer_confirmed",
    "transfer_failed",
    "transfer_uncertain",
    "fact_recorded",
)
# Bounty-wide events. Every other event is about one claim and names it; an
# open slot is cancelled or reopened without one.
BOUNTY_CLAIMLESS_EVENT_KINDS = (
    "revision_published",
    "round_opened",
    "claims_paused",
    "claims_resumed",
    "reviewer_reassigned",
    "slot_cancelled",
    "slot_reopened",
)
# Slots a claim occupies or once occupied; an open slot has no claim.
BOUNTY_CLAIMED_SLOT_STATUSES = (
    "held",
    "claimed",
    "submitted",
    "rework",
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
)
BOUNTY_REFUND_REASONS = (
    "hold_expired",
    "slot_lost",
    "identity_changed",
    "duplicate_payment",
    "cancelled",
    "system_fault",
)
BOUNTY_OBLIGATION_REASONS = (
    *BOUNTY_REFUND_REASONS,
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "accepted_work",
)
BOUNTY_TRANSFER_STATES = ("dispatched", "confirmed", "failed", "expired", "uncertain")
BOUNTY_NONCE_ACTIONS = ("claim", "submit", "withdraw", "appeal")
BOUNTY_EVALUATION_KINDS = ("estimate", "actual")
BOUNTY_EVALUATION_METRICS = (
    "build_hours",
    "reviewer_hours",
    "integration_hours",
    "operator_hours",
    "turnaround_days",
)
BOUNTY_EVALUATION_DECISIONS = ("expand", "revise", "stop")
BOUNTY_EVALUATION_INTEGRATION = (
    "not_integrated",
    "integrating",
    "integrated",
    "adopted",
    "not_adopted",
)
# The largest value an evaluation metric records. The bound also refuses NaN
# and infinity, which PostgreSQL orders above every number.
BOUNTY_EVALUATION_MAX_VALUE = 1_000_000


class Bounty(Base):
    """One build bounty, identified by its public GitHub issue. Append-only."""

    __tablename__ = "bounties"
    bounty_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    repo: Mapped[str] = mapped_column(Text, nullable=False)
    issue_number: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("repo", "issue_number"),
        CheckConstraint("issue_number > 0", name="issue"),
        # One canonical spelling per repository; GitHub ignores case.
        CheckConstraint("repo = lower(repo)", name="repo"),
    )


class BountyRevision(Base):
    """The signed public terms of one bounty revision. Append-only."""

    __tablename__ = "bounty_revisions"
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    public_interfaces: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_evidence: Mapped[str] = mapped_column(Text, nullable=False)
    dependencies: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    reviewer_login: Mapped[str] = mapped_column(Text, nullable=False)
    entry_fee_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reward_pool_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payout_asset: Mapped[str] = mapped_column(
        Text, nullable=False, default="alpha", server_default="alpha"
    )
    reward_pool_credits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    attempts_per_round: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_days: Mapped[int] = mapped_column(Integer, nullable=False)
    review_days: Mapped[int] = mapped_column(Integer, nullable=False)
    hold_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    funding_mode: Mapped[str] = mapped_column(Text, nullable=False)
    fee_escrow_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    fee_escrow_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    spec_digest: Mapped[str] = mapped_column(Text, nullable=False)
    # Private operator identities; never part of the signed public terms.
    reviewer_actor: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        PrimaryKeyConstraint("bounty_id", "revision"),
        # The target of a claim's reference to the terms it signed.
        UniqueConstraint(
            "bounty_id",
            "revision",
            "spec_digest",
            "funding_mode",
            "entry_fee_alpha_rao",
            "fee_escrow_coldkey",
            "fee_escrow_hotkey",
        ),
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        CheckConstraint(
            "revision > 0 AND spec_digest ~ '^[0-9a-f]{64}$'"
            " AND entry_fee_alpha_rao >= 0 AND reward_pool_alpha_rao >= 0"
            " AND attempts_per_round BETWEEN 1 AND 10"
            " AND delivery_days BETWEEN 1 AND 60 AND review_days BETWEEN 1 AND 60"
            " AND hold_minutes BETWEEN 1 AND 1440"
            " AND funding_mode IN ('rehearsal','live')",
            name="terms",
        ),
        CheckConstraint(
            "payout_asset IN ('alpha','ditto_credits')"
            " AND ((payout_asset = 'alpha' AND reward_pool_credits IS NULL)"
            " OR (payout_asset = 'ditto_credits' AND reward_pool_credits IS NOT NULL"
            " AND reward_pool_credits > 0 AND reward_pool_alpha_rao = 0))",
            name="payout_asset",
        ),
    )


class BountyRound(Base):
    """A round of paid slots, opened under one revision. Append-only."""

    __tablename__ = "bounty_rounds"
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    opened_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (
        PrimaryKeyConstraint("bounty_id", "round"),
        ForeignKeyConstraint(
            ["bounty_id", "opened_revision"],
            ["bounty_revisions.bounty_id", "bounty_revisions.revision"],
        ),
        CheckConstraint("round > 0", name="round"),
    )


class BountySlot(Base):
    """One paid slot. Its identity never changes; its status, current claim
    and deadline do, with every change in the public event trail."""

    __tablename__ = "bounty_slots"
    slot_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    status_changed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    claim_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    review_due_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    __table_args__ = (
        UniqueConstraint("bounty_id", "round", "position"),
        # The target of references that must stay within the slot's bounty.
        UniqueConstraint("slot_id", "bounty_id"),
        ForeignKeyConstraint(
            ["bounty_id", "round"], ["bounty_rounds.bounty_id", "bounty_rounds.round"]
        ),
        ForeignKeyConstraint(
            ["claim_id", "bounty_id"],
            ["bounty_claims.claim_id", "bounty_claims.bounty_id"],
            use_alter=True,
        ),
        # A slot's claim is a claim of that slot.
        ForeignKeyConstraint(
            ["slot_id", "claim_id"],
            ["bounty_claims.slot_id", "bounty_claims.claim_id"],
            use_alter=True,
        ),
        CheckConstraint("position > 0", name="position"),
        CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in BOUNTY_SLOT_STATUSES) + ")",
            name="status",
        ),
        CheckConstraint(
            "(status <> 'open' OR claim_id IS NULL) AND (status NOT IN ("
            + ",".join(f"'{s}'" for s in BOUNTY_CLAIMED_SLOT_STATUSES)
            + ") OR claim_id IS NOT NULL)"
            " AND (status <> 'claimed' OR deadline_at IS NOT NULL)"
            " AND (status <> 'rework' OR deadline_at IS NOT NULL)"
            " AND (status <> 'submitted' OR review_due_at IS NOT NULL)",
            name="claim",
        ),
    )


class BountyEvent(Base):
    """The public, append-only status trail of a bounty."""

    __tablename__ = "bounty_events"
    event_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    round: Mapped[int | None] = mapped_column(Integer, nullable=True)
    slot_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    claim_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    appeal_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    obligation_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    # A deadline transition is stamped at its deadline; this is when a request
    # or sweep wrote it, which can be later. Unset for every other event.
    noticed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    __table_args__ = (
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        # Every reference stays within the event's own bounty.
        ForeignKeyConstraint(
            ["bounty_id", "revision"],
            ["bounty_revisions.bounty_id", "bounty_revisions.revision"],
        ),
        ForeignKeyConstraint(
            ["bounty_id", "round"], ["bounty_rounds.bounty_id", "bounty_rounds.round"]
        ),
        ForeignKeyConstraint(
            ["slot_id", "bounty_id"], ["bounty_slots.slot_id", "bounty_slots.bounty_id"]
        ),
        ForeignKeyConstraint(
            ["claim_id", "bounty_id"],
            ["bounty_claims.claim_id", "bounty_claims.bounty_id"],
        ),
        # An event naming a claim and a slot names the slot that claim holds.
        ForeignKeyConstraint(
            ["slot_id", "claim_id"], ["bounty_claims.slot_id", "bounty_claims.claim_id"]
        ),
        # The target of an appeal's reference to an event of its own claim.
        UniqueConstraint("event_id", "claim_id"),
        ForeignKeyConstraint(["submission_id"], ["bounty_submissions.submission_id"]),
        ForeignKeyConstraint(["appeal_id"], ["bounty_appeals.appeal_id"]),
        ForeignKeyConstraint(["obligation_id"], ["bounty_obligations.obligation_id"]),
        # An event's submission, appeal and obligation belong to its claim.
        ForeignKeyConstraint(
            ["claim_id", "submission_id"],
            ["bounty_submissions.claim_id", "bounty_submissions.submission_id"],
        ),
        ForeignKeyConstraint(
            ["claim_id", "appeal_id"],
            ["bounty_appeals.claim_id", "bounty_appeals.appeal_id"],
        ),
        ForeignKeyConstraint(
            ["claim_id", "obligation_id"],
            ["bounty_obligations.claim_id", "bounty_obligations.obligation_id"],
        ),
        # A NULL claim would skip those composite keys, so a reference needs one.
        CheckConstraint(
            "(submission_id IS NULL OR claim_id IS NOT NULL)"
            " AND (appeal_id IS NULL OR claim_id IS NOT NULL)",
            name="review_refs",
        ),
        CheckConstraint(
            "obligation_id IS NULL OR claim_id IS NOT NULL", name="obligation_ref"
        ),
        CheckConstraint(
            "claim_id IS NOT NULL OR kind IN ("
            + ",".join(f"'{k}'" for k in BOUNTY_CLAIMLESS_EVENT_KINDS)
            + ")",
            name="claim_scope",
        ),
        CheckConstraint(
            "kind IN (" + ",".join(f"'{k}'" for k in BOUNTY_EVENT_KINDS) + ")",
            name="kind",
        ),
        CheckConstraint(
            "noticed_at IS NULL OR noticed_at >= recorded_at",
            name="noticed_after_recorded",
        ),
        Index("bounty_events_bounty_idx", "bounty_id", "event_id"),
    )


class BountyClaimControl(Base):
    """An operator pause or resume of new claims. Append-only; latest wins."""

    __tablename__ = "bounty_claim_controls"
    control_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        Index("bounty_claim_controls_bounty_idx", "bounty_id", "control_id"),
    )


class BountyActionNonce(Base):
    """One row per signed bounty action nonce, across every action. Append-only.

    Unlike a validator replay guard, it is never pruned: each row is the nonce
    of the claim, submission, withdrawal or appeal it authorized, which keeps
    it by foreign key, and a refused action writes none. It grows only with
    recorded actions.
    """

    __tablename__ = "bounty_action_nonces"
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        CheckConstraint(
            "action IN (" + ",".join(f"'{a}'" for a in BOUNTY_NONCE_ACTIONS) + ")",
            name="action",
        ),
    )


class BountyClaim(Base):
    """A signed claim and the hold it placed on one slot. Append-only.

    The payee of record is the signed coldkey, which was Owner(hotkey) at a
    finalized block when the claim was accepted; a later owner never moves it.
    """

    __tablename__ = "bounty_claims"
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    spec_digest: Mapped[str] = mapped_column(Text, nullable=False)
    slot_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    payee_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    github_login: Mapped[str] = mapped_column(Text, nullable=False)
    team_digest: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    owner_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    owner_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    github_link_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    github_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cla_signature_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    funding_mode: Mapped[str] = mapped_column(Text, nullable=False)
    fee_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee_escrow_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    fee_escrow_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    held_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    hold_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("nonce"),
        # The target of references that must stay within the claim's bounty.
        UniqueConstraint("claim_id", "bounty_id"),
        # The target of references to a claim together with the slot it holds.
        UniqueConstraint("slot_id", "claim_id"),
        # A claim carries the exact terms of the revision it signed.
        ForeignKeyConstraint(
            [
                "bounty_id",
                "revision",
                "spec_digest",
                "funding_mode",
                "fee_alpha_rao",
                "fee_escrow_coldkey",
                "fee_escrow_hotkey",
            ],
            [
                "bounty_revisions.bounty_id",
                "bounty_revisions.revision",
                "bounty_revisions.spec_digest",
                "bounty_revisions.funding_mode",
                "bounty_revisions.entry_fee_alpha_rao",
                "bounty_revisions.fee_escrow_coldkey",
                "bounty_revisions.fee_escrow_hotkey",
            ],
        ),
        ForeignKeyConstraint(
            ["slot_id", "bounty_id"], ["bounty_slots.slot_id", "bounty_slots.bounty_id"]
        ),
        ForeignKeyConstraint(["nonce"], ["bounty_action_nonces.nonce"]),
        ForeignKeyConstraint(["github_link_id"], ["miner_github_links.link_id"]),
        ForeignKeyConstraint(["cla_signature_id"], ["cla_signatures.signature_id"]),
        CheckConstraint(
            "key_kind IN ('hotkey','coldkey') AND fee_alpha_rao > 0"
            " AND hold_expires_at > held_at AND github_user_id > 0"
            " AND funding_mode IN ('rehearsal','live')"
            " AND (key_kind = 'coldkey' OR signer = hotkey)"
            " AND (key_kind = 'hotkey' OR signer = payee_coldkey)"
            " AND spec_digest ~ '^[0-9a-f]{64}$' AND team_digest ~ '^[0-9a-f]{64}$'",
            name="claim",
        ),
        Index("bounty_claims_bounty_idx", "bounty_id"),
        Index("bounty_claims_slot_idx", "slot_id"),
    )


class BountyFeePayment(Base):
    """A verified entry-fee receipt; it can be charged at most once. Append-only."""

    __tablename__ = "bounty_fee_payments"
    block_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    extrinsic_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    payer_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    amount_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        # The target of an obligation's composite reference to its payment.
        UniqueConstraint("claim_id", "block_hash", "extrinsic_index", "payer_coldkey"),
        CheckConstraint(
            "amount_alpha_rao > 0 AND extrinsic_index >= 0 AND block_number >= 0"
            " AND outcome IN ('allocated','refund_owed')",
            name="payment",
        ),
        Index(
            "bounty_fee_payments_allocated_idx",
            "claim_id",
            unique=True,
            postgresql_where=text("outcome = 'allocated'"),
        ),
    )


class BountyObligation(Base):
    """Money a bounty decision commits Platform to. Append-only.

    A fee refund or a retained fee follows one receipt; an award pays for
    accepted work. Recording an obligation never moves funds: only approved
    transfers do.
    """

    __tablename__ = "bounty_obligations"
    obligation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    asset: Mapped[str] = mapped_column(
        Text, nullable=False, default="alpha", server_default="alpha"
    )
    payee_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    amount_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_credits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    extrinsic_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    # Awards only: the accepted submission, public credit, and (privately) who
    # decided it.
    submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (
        # One obligation per receipt: its refund, or its fee's one disposition.
        UniqueConstraint("block_hash", "extrinsic_index"),
        # The target of an event's reference to an obligation of its claim.
        UniqueConstraint("claim_id", "obligation_id"),
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        # An obligation's claim belongs to the obligation's own bounty.
        ForeignKeyConstraint(
            ["claim_id", "bounty_id"],
            ["bounty_claims.claim_id", "bounty_claims.bounty_id"],
        ),
        # A fee obligation is the payment of its own claim, owed to its payer.
        ForeignKeyConstraint(
            ["claim_id", "block_hash", "extrinsic_index", "payee_coldkey"],
            [
                "bounty_fee_payments.claim_id",
                "bounty_fee_payments.block_hash",
                "bounty_fee_payments.extrinsic_index",
                "bounty_fee_payments.payer_coldkey",
            ],
        ),
        # An award credits a submission of its own claim.
        ForeignKeyConstraint(
            ["claim_id", "submission_id"],
            ["bounty_submissions.claim_id", "bounty_submissions.submission_id"],
        ),
        CheckConstraint(
            "kind IN ('fee_refund','fee_retained','award')"
            " AND asset IN ('alpha','ditto_credits')"
            " AND ((asset = 'alpha' AND amount_alpha_rao > 0"
            " AND amount_credits IS NULL)"
            " OR (asset = 'ditto_credits' AND kind = 'award'"
            " AND amount_alpha_rao = 0 AND amount_credits IS NOT NULL"
            " AND amount_credits > 0))"
            " AND reason IN ("
            + ",".join(f"'{r}'" for r in BOUNTY_OBLIGATION_REASONS)
            + ")"
            " AND (kind = 'award') = (block_hash IS NULL)"
            " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
            " AND (kind = 'award') = (submission_id IS NOT NULL)"
            " AND (kind = 'award') = (actor IS NOT NULL)"
            " AND (kind = 'award') = (decision_reason IS NOT NULL)"
            " AND (kind = 'award' OR attribution IS NULL)",
            name="obligation",
        ),
        Index("bounty_obligations_claim_idx", "claim_id"),
        Index(
            "bounty_obligations_award_idx",
            "claim_id",
            unique=True,
            postgresql_where=text("kind = 'award'"),
        ),
    )


class BountyWithdrawal(Base):
    """A claimant's signed withdrawal; the entry fee is retained. Append-only."""

    __tablename__ = "bounty_withdrawals"
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    withdrawn_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("nonce"),
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        ForeignKeyConstraint(["nonce"], ["bounty_action_nonces.nonce"]),
        CheckConstraint("key_kind IN ('hotkey','coldkey')", name="withdrawal"),
    )


class BountySubmission(Base):
    """A signed submission of one exact commit for review. Append-only."""

    __tablename__ = "bounty_submissions"
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    head_sha: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    review_due_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("nonce"),
        # The target of a review's composite reference to its submission.
        UniqueConstraint("claim_id", "submission_id"),
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        ForeignKeyConstraint(["nonce"], ["bounty_action_nonces.nonce"]),
        CheckConstraint(
            "pr_number > 0 AND head_sha ~ '^[0-9a-f]{40}$'"
            " AND key_kind IN ('hotkey','coldkey') AND review_due_at > submitted_at",
            name="submission",
        ),
        Index("bounty_submissions_claim_idx", "claim_id"),
    )


class BountyReview(Base):
    """The reviewer's one decision on one submission. Append-only."""

    __tablename__ = "bounty_reviews"
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    rework_deadline_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # Private: the operator who decided.
    reviewer_actor: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        # A review decides a submission of its own claim.
        ForeignKeyConstraint(
            ["claim_id", "submission_id"],
            ["bounty_submissions.claim_id", "bounty_submissions.submission_id"],
        ),
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        CheckConstraint(
            "decision IN ('accept','changes_requested','reject')"
            " AND (decision = 'changes_requested') = (rework_deadline_at IS NOT NULL)"
            " AND (decision = 'accept' OR attribution IS NULL)",
            name="review",
        ),
    )


class BountyReviewerAssignment(Base):
    """An operator reassignment of a bounty's reviewer. Append-only; latest wins."""

    __tablename__ = "bounty_reviewer_assignments"
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    reviewer_actor: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        Index("bounty_reviewer_assignments_bounty_idx", "bounty_id", "assignment_id"),
    )


class BountyAppeal(Base):
    """A claimant's signed appeal of one public decision. Append-only."""

    __tablename__ = "bounty_appeals"
    appeal_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    subject_event_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Private unless the appellant publishes it; the digest is public.
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reason_digest: Mapped[str] = mapped_column(Text, nullable=False)
    nonce: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    key_kind: Mapped[str] = mapped_column(Text, nullable=False)
    signer: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    filed_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint("nonce"),
        UniqueConstraint("subject_event_id"),
        # The target of an event's reference to an appeal of its claim.
        UniqueConstraint("claim_id", "appeal_id"),
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        # The appealed decision must be an event of the appeal's own claim.
        ForeignKeyConstraint(
            ["subject_event_id", "claim_id"],
            ["bounty_events.event_id", "bounty_events.claim_id"],
        ),
        ForeignKeyConstraint(["nonce"], ["bounty_action_nonces.nonce"]),
        CheckConstraint(
            "reason_digest ~ '^[0-9a-f]{64}$' AND key_kind IN ('hotkey','coldkey')",
            name="appeal",
        ),
    )


class BountyAppealDecision(Base):
    """An operator's decision on one appeal. Append-only."""

    __tablename__ = "bounty_appeal_decisions"
    appeal_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    upheld: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    # Upholding restores a delivery deadline; it is part of the decision.
    restored_deadline_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    __table_args__ = (
        ForeignKeyConstraint(["appeal_id"], ["bounty_appeals.appeal_id"]),
        CheckConstraint(
            "upheld = (restored_deadline_at IS NOT NULL)", name="restored_deadline"
        ),
    )


class BountySlotAction(Base):
    """An operator cancellation or reopening of one slot. Append-only."""

    __tablename__ = "bounty_slot_actions"
    action_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    slot_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    claim_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    cancel_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The slot's status when the action applied; a reopened claim keeps it as
    # its own outcome.
    prior_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["slot_id"], ["bounty_slots.slot_id"]),
        # The claim an action names is the claim of that slot.
        ForeignKeyConstraint(
            ["slot_id", "claim_id"], ["bounty_claims.slot_id", "bounty_claims.claim_id"]
        ),
        CheckConstraint(
            "action IN ('cancel','reopen')"
            " AND (action = 'cancel') = (cancel_kind IS NOT NULL)"
            " AND (cancel_kind IS NULL OR cancel_kind IN ('team','system_fault'))"
            " AND (action <> 'cancel'"
            " OR prior_status IN ('open','claimed','submitted','rework'))"
            " AND (action <> 'reopen'"
            " OR prior_status IN ('expired','withdrawn','rejected','cancelled'))",
            name="slot_action",
        ),
    )


class BountyPayoutPolicy(Base):
    """Approval thresholds in alpha rao (and optional Ditto credits), as revisions."""

    __tablename__ = "bounty_payout_policies"
    revision: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False
    )
    single_approver_max_alpha_rao: Mapped[int] = mapped_column(
        BigInteger, nullable=False
    )
    dual_approver_max_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    single_approver_max_credits: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    dual_approver_max_credits: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        CheckConstraint(
            "revision > 0 AND single_approver_max_alpha_rao >= 0"
            " AND dual_approver_max_alpha_rao >= single_approver_max_alpha_rao",
            name="policy",
        ),
        CheckConstraint(
            "(single_approver_max_credits IS NULL) ="
            " (dual_approver_max_credits IS NULL)"
            " AND (single_approver_max_credits IS NULL"
            " OR (single_approver_max_credits >= 0"
            " AND dual_approver_max_credits >= single_approver_max_credits))",
            name="policy_credits",
        ),
    )


class BountyObligationApproval(Base):
    """One operator's approval of one obligation round. Append-only.

    It binds the payee, the amount and the payout policy revision in force.
    """

    __tablename__ = "bounty_obligation_approvals"
    approval_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    obligation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    asset: Mapped[str] = mapped_column(
        Text, nullable=False, default="alpha", server_default="alpha"
    )
    payee_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    amount_alpha_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount_credits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("obligation_id", "round", "actor", "policy_revision"),
        ForeignKeyConstraint(["obligation_id"], ["bounty_obligations.obligation_id"]),
        ForeignKeyConstraint(["policy_revision"], ["bounty_payout_policies.revision"]),
        CheckConstraint(
            "round > 0 AND asset IN ('alpha','ditto_credits')"
            " AND ((asset = 'alpha' AND amount_alpha_rao > 0"
            " AND amount_credits IS NULL)"
            " OR (asset = 'ditto_credits' AND amount_alpha_rao = 0"
            " AND amount_credits IS NOT NULL AND amount_credits > 0))",
            name="approval",
        ),
    )


class BountyTransfer(Base):
    """One dispatch of an approved obligation. Only its outcome moves forward."""

    __tablename__ = "bounty_transfers"
    transfer_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    obligation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    asset: Mapped[str] = mapped_column(
        Text, nullable=False, default="alpha", server_default="alpha"
    )
    executor: Mapped[str] = mapped_column(Text, nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    extrinsic_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payee_ditto_user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    ditto_link_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    dispatched_block_number: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    abandon_scan_through_block: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    dispatched_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    __table_args__ = (
        UniqueConstraint("obligation_id", "round"),
        ForeignKeyConstraint(["obligation_id"], ["bounty_obligations.obligation_id"]),
        CheckConstraint(
            "state IN ("
            + ",".join(f"'{s}'" for s in BOUNTY_TRANSFER_STATES)
            + ") AND round > 0 AND asset IN ('alpha','ditto_credits')"
            " AND (state IN ('dispatched','uncertain')) = (settled_at IS NULL)"
            " AND ((asset = 'alpha'"
            " AND (state = 'confirmed') = (block_hash IS NOT NULL)"
            " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
            " AND (block_hash IS NULL) = (block_number IS NULL)"
            " AND payee_ditto_user_id IS NULL"
            " AND ditto_link_source IS NULL"
            " AND idempotency_key IS NULL"
            " AND external_receipt IS NULL)"
            " OR (asset = 'ditto_credits'"
            " AND block_hash IS NULL"
            " AND block_number IS NULL"
            " AND extrinsic_index IS NULL"
            " AND payee_ditto_user_id IS NOT NULL"
            " AND length(payee_ditto_user_id) BETWEEN 1 AND 128"
            " AND ditto_link_source IN ('coldkey','hotkey')"
            " AND idempotency_key IS NOT NULL"
            " AND length(idempotency_key) BETWEEN 8 AND 128"
            " AND (state = 'confirmed') = (external_receipt IS NOT NULL)))",
            name="transfer",
        ),
        CheckConstraint(
            "dispatched_block_number IS NULL OR dispatched_block_number > 0",
            name="bounty_transfers_dispatched_block_positive",
        ),
        CheckConstraint(
            "abandon_scan_through_block IS NULL OR abandon_scan_through_block > 0",
            name="bounty_transfers_abandon_scan_block_positive",
        ),
        Index(
            "bounty_transfers_live_idx",
            "obligation_id",
            unique=True,
            postgresql_where=text("state IN ('dispatched','uncertain','confirmed')"),
        ),
        Index(
            "bounty_transfers_live_receipt_idx",
            "block_hash",
            "extrinsic_index",
            unique=True,
            postgresql_where=text("block_hash IS NOT NULL AND simulated = false"),
        ),
        Index(
            "bounty_transfers_live_external_receipt_idx",
            "external_receipt",
            unique=True,
            postgresql_where=text("external_receipt IS NOT NULL AND simulated = false"),
        ),
        Index(
            "bounty_transfers_idempotency_key_idx",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL AND simulated = false"),
        ),
    )


class BountyTransferReconciliation(Base):
    """Who reconciled a transfer, what they asked for, and what it showed.

    Append-only. A check that leaves the transfer uncertain is recorded too.
    """

    __tablename__ = "bounty_transfer_reconciliations"
    reconciliation_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    transfer_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    # The rehearsal outcome requested; None for a live executor's chain lookup.
    requested: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["transfer_id"], ["bounty_transfers.transfer_id"]),
        CheckConstraint(
            "state IN ("
            + ",".join(f"'{s}'" for s in BOUNTY_TRANSFER_STATES)
            + ") AND (requested IS NULL OR requested IN "
            "('confirmed','failed','expired','unknown'))",
            name="reconciliation",
        ),
        Index("bounty_transfer_reconciliations_transfer_idx", "transfer_id"),
    )


class BountyDeliveryFact(Base):
    """A public merge, deployment or adoption fact. Never a payment condition."""

    __tablename__ = "bounty_delivery_facts"
    fact_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    claim_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint("claim_id", "kind"),
        ForeignKeyConstraint(["claim_id"], ["bounty_claims.claim_id"]),
        CheckConstraint(
            "kind IN ('merged','deployed','adopted') AND length(reference) > 0",
            name="fact",
        ),
    )


class BountyEvaluationEntry(Base):
    """One estimate or actual of a bounty's evaluation metric. Append-only.

    The latest entry of a bounty's kind and metric is the current one; the
    entries before it stay as its history.
    """

    __tablename__ = "bounty_evaluation_entries"
    entry_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    metric: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Private: why the operator recorded it, and who.
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        CheckConstraint(
            "kind IN ("
            + ",".join(f"'{k}'" for k in BOUNTY_EVALUATION_KINDS)
            + ") AND metric IN ("
            + ",".join(f"'{m}'" for m in BOUNTY_EVALUATION_METRICS)
            + f") AND value >= 0 AND value <= {BOUNTY_EVALUATION_MAX_VALUE}"
            " AND (note IS NULL OR length(btrim(note)) > 0)"
            " AND length(btrim(reason)) > 0",
            name="entry",
        ),
        Index(
            "bounty_evaluation_entries_bounty_idx",
            "bounty_id",
            "kind",
            "metric",
            "entry_id",
        ),
    )


class BountyEvaluationDecision(Base):
    """An operator decision on a bounty's pilot. Append-only; latest wins."""

    __tablename__ = "bounty_evaluation_decisions"
    decision_id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True
    )
    bounty_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    integration_status: Mapped[str] = mapped_column(Text, nullable=False)
    reasons: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    __table_args__ = (
        ForeignKeyConstraint(["bounty_id"], ["bounties.bounty_id"]),
        CheckConstraint(
            "decision IN ("
            + ",".join(f"'{d}'" for d in BOUNTY_EVALUATION_DECISIONS)
            + ") AND integration_status IN ("
            + ",".join(f"'{s}'" for s in BOUNTY_EVALUATION_INTEGRATION)
            + ") AND length(btrim(reasons)) > 0",
            name="decision",
        ),
        Index("bounty_evaluation_decisions_bounty_idx", "bounty_id", "decision_id"),
    )


class GeneratorCompetitionSettingsRevision(Base):
    """Append-only operator policy for the shadow generator competition.

    Each revision stores the whole policy (mode, panel size, scoring
    parameters, freshness window, upload limits); see
    ``ditto.api_models.generator`` for the bounds. An empty table resolves to
    ``mode=off``, so deploying the lane accepts no uploads.
    """

    __tablename__ = "generator_competition_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="generator_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64", name="generator_settings_checksum_check"
        ),
        CheckConstraint(
            "parent_revision >= 0", name="generator_settings_parent_revision_check"
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="generator_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="generator_settings_actor_check",
        ),
        UniqueConstraint(
            "scope", "parent_revision", name="generator_settings_scope_parent_key"
        ),
    )


class GeneratorSubmission(Base):
    """One generator-competition submission: a generator's Go source archive.

    ``source_bytes`` are the exact uploaded archive and ``source_sha256`` their
    digest (the identity the miner signed and the scorer re-checks);
    ``tree_sha256`` identifies the file tree regardless of packing. Source is
    private: no public or miner endpoint serves it.

    A hotkey has at most one ``active`` submission; uploading a new one
    supersedes it. An active submission is leased for a run whenever
    ``next_run_at`` passes (immediately after upload, then every rescore
    interval) and is ``rejected`` when a run proves it broken, nondeterministic,
    or a behavioral copy. The lease columns describe the one in-flight run.
    """

    __tablename__ = "generator_submissions"

    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    tree_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    source_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    module: Mapped[str] = mapped_column(Text, nullable=False)
    go_version: Mapped[str] = mapped_column(Text, nullable=False)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    status_reason: Mapped[str | None] = mapped_column(Text)
    next_run_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_run_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    submitted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    qualified_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """When a qualification run passed (build, every seed valid, deterministic,
    not a probe copy). Only qualified submissions are eligible for round
    columns; rotating the probe seed clears it so every generator re-probes."""
    public_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    """The operator-registered public default generator. It fills round
    columns while too few miner generators qualify, is owned by nobody, and
    never appears on the generator ledger."""
    round_score: Mapped[float | None] = mapped_column(Float)
    round_scored_index: Mapped[int | None] = mapped_column(BigInteger)
    """The latest scored round this generator had a column in, and its column
    score there; columns are filled best-first from these."""
    prescreen_score: Mapped[float | None] = mapped_column(Float)
    prescreen_index: Mapped[int | None] = mapped_column(BigInteger)
    """The latest pre-screen (:class:`GeneratorPrescreen`) this generator had
    a column in, and its column score there when that pre-screen scored. A
    pre-screen score only orders the challenger queue; it is never paid."""
    single_pass_score: Mapped[float | None] = mapped_column(Float)
    single_pass_index: Mapped[int | None] = mapped_column(BigInteger)
    """The single-pass batch (:class:`GeneratorPrescreen` of kind
    ``single_pass``) that is measuring or measured this generator, and its
    column score there. In ``enforce`` the score is copied to ``round_score``
    with no ``round_scored_index``."""
    single_pass_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    single_pass_retry_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    """Batches that failed to measure this generator through no fault of its
    own, and when it may join another."""
    single_pass_first_index: Mapped[int | None] = mapped_column(BigInteger)
    """The batch of its first pass, once a close call sent it for a second."""
    single_pass_final_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    """When every check on ``single_pass_score`` was done. Until then the score
    is provisional and never copied to ``round_score``."""
    name: Mapped[str | None] = mapped_column(Text)
    """Optional miner-chosen display name (1-64 characters), shown with the
    miner's profile on the public generator pages. ``None`` renders a short
    submission id."""
    copy_held_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """When a hold was placed: by the generator unreleased-copy check, or by an
    operator for review (:attr:`review_held`). While non-null on an active
    submission, it is never leased, seated, or paid until an operator clears or
    rejects it."""
    copy_hold_reason: Mapped[str | None] = mapped_column(Text)
    """Miner-visible hold reason citing only the candidate's own locations."""
    copy_hold_matched_submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True)
    )
    """Top matched earlier unreleased generator submission (operator-only).
    The copy check always sets it; an operator's review hold never does."""
    copy_hold_cleared_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    """When an operator cleared a copy hold on this submission."""
    copy_hold_cleared_by: Mapped[str | None] = mapped_column(Text)
    """Operator actor who cleared the copy hold."""

    @property
    def review_held(self) -> bool:
        """The hold is an operator's review, not a copy check's finding."""
        return (
            self.copy_held_at is not None
            and self.copy_hold_matched_submission_id is None
        )

    __table_args__ = (
        UniqueConstraint("source_sha256", name="generator_submissions_sha256_key"),
        CheckConstraint(
            "name IS NULL OR char_length(name) BETWEEN 1 AND 64",
            name="generator_submissions_name_check",
        ),
        CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$' AND tree_sha256 ~ '^[0-9a-f]{64}$'",
            name="generator_submissions_digest_check",
        ),
        CheckConstraint(
            "status IN ('active', 'superseded', 'rejected')",
            name="generator_submissions_status_check",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes = octet_length(source_bytes) "
            "AND size_bytes <= 4194304",
            name="generator_submissions_size_check",
        ),
        CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL) "
            "AND (lease_id IS NULL) = (lease_run_id IS NULL)",
            name="generator_submissions_lease_check",
        ),
        CheckConstraint("attempts >= 0", name="generator_submissions_attempts_check"),
        Index(
            "generator_submissions_hotkey_idx",
            "miner_hotkey",
            text("submitted_at DESC"),
        ),
        Index(
            "generator_submissions_runnable_idx",
            "next_run_at",
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "generator_submissions_copy_held_idx",
            "copy_held_at",
            postgresql_where=text("status = 'active' AND copy_held_at IS NOT NULL"),
        ),
        Index("generator_submissions_tree_idx", "tree_sha256"),
        Index(
            "generator_submissions_public_default_key",
            text("(public_default)"),
            unique=True,
            postgresql_where=text("public_default AND status = 'active'"),
        ),
    )


class GeneratorSubmissionPayment(Base):
    """The finalized TAO transfer that funded one generator upload.

    Written only while the generator setting ``upload_fee_required`` is on.
    The primary key ``(block_hash, extrinsic_index)`` stops one proof funding
    two generator uploads; the upload paths refuse a proof already recorded in
    :class:`EvaluationPayment` (and agent uploads one recorded here) under a
    shared per-proof advisory lock, so a transfer funds exactly one upload
    across both lanes. Columns mirror :class:`EvaluationPayment`.
    """

    __tablename__ = "generator_submission_payments"

    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Coldkey that owned the hotkey and signed the transfer at payment time."""
    amount_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tao_usd_rate: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    dest_address: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    """On-chain block timestamp."""
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "block_hash",
            "extrinsic_index",
            name="generator_submission_payments_pkey",
        ),
        UniqueConstraint(
            "submission_id", name="generator_submission_payments_submission_key"
        ),
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="RESTRICT",
            name="generator_submission_payments_submission_fkey",
        ),
        CheckConstraint(
            "block_hash = lower(block_hash)",
            name="generator_submission_payments_block_hash_check",
        ),
        CheckConstraint(
            "extrinsic_index >= 0",
            name="generator_submission_payments_extrinsic_index_check",
        ),
        CheckConstraint(
            "amount_rao > 0", name="generator_submission_payments_amount_rao_check"
        ),
        CheckConstraint(
            "tao_usd_rate IS NULL OR tao_usd_rate > 0",
            name="generator_submission_payments_tao_usd_rate_check",
        ),
        Index("generator_submission_payments_miner_coldkey_idx", "miner_coldkey"),
    )


class GeneratorProbeEpoch(Base):
    """A secret seed every generator run also generates (never panel-run).

    Generators that emit the same cases on the same secret seed are the same
    program; ``generator_probe_results`` stores each submission's probe
    fingerprints per epoch so a later upload can be recognized as a copy of an
    earlier one. Exactly one epoch is current (``retired_at IS NULL``). The
    seed is never served to miners or public endpoints.
    """

    __tablename__ = "generator_probe_epochs"

    epoch: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    seed: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    retired_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "seed ~ '^[0-9a-f]{64}$'", name="generator_probe_epochs_seed_check"
        ),
        Index(
            "generator_probe_epochs_current_key",
            text("(retired_at IS NULL)"),
            unique=True,
            postgresql_where=text("retired_at IS NULL"),
        ),
    )


class GeneratorScorerHeartbeat(Base):
    """The latest capability one generator scorer advertised on a work poll.

    ``min_cases``/``max_cases`` are the case bounds the scorer build's pack
    contract accepts (``challenge.MinCases``/``MaxCases``); both are NULL for a
    scorer that predates advertising. Platform refuses qualification and round
    work, and settings writes, outside the live scorer's bounds.

    ``grading_bench_versions`` is the ascending list of pack grading policies
    the build advertises (``challenge.SupportedGradingBenchVersions``); NULL for
    a scorer that predates the list, which Platform treats as v13-only. A round
    opens and leases at version N, and a qualification requests N, only for a
    scorer listing N.
    """

    __tablename__ = "generator_scorer_heartbeats"

    scorer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    scorer_version: Mapped[str] = mapped_column(Text, nullable=False)
    min_cases: Mapped[int | None] = mapped_column(Integer)
    max_cases: Mapped[int | None] = mapped_column(Integer)
    sandbox: Mapped[str | None] = mapped_column(Text)
    build_revision: Mapped[str | None] = mapped_column(Text)
    grading_bench_versions: Mapped[list[int] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    dueling_work_kinds: Mapped[list[str] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    """Dueling-bench work kinds (``slice``, ``battery``) the scorer advertised
    on its ``dueling-work`` poll; NULL for a scorer that never polled it."""
    last_poll: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "dueling_work_kinds IS NULL "
            "OR (jsonb_typeof(dueling_work_kinds) = 'array' "
            "AND jsonb_array_length(dueling_work_kinds) BETWEEN 1 AND 8)",
            name="generator_scorer_heartbeats_dueling_kinds_check",
        ),
        CheckConstraint(
            "grading_bench_versions IS NULL "
            "OR (jsonb_typeof(grading_bench_versions) = 'array' "
            "AND jsonb_array_length(grading_bench_versions) BETWEEN 1 AND 16)",
            name="generator_scorer_heartbeats_grading_versions_check",
        ),
        CheckConstraint(
            "(min_cases IS NULL) = (max_cases IS NULL) "
            "AND (min_cases IS NULL OR (min_cases >= 1 AND max_cases >= min_cases))",
            name="generator_scorer_heartbeats_cases_check",
        ),
        CheckConstraint(
            "last_poll IN ('qualification', 'round', 'dueling')",
            name="generator_scorer_heartbeats_poll_check",
        ),
    )


class GeneratorOperatorAction(Base):
    """Append-only audit of operator actions on the generator competition.

    One row per write an operator makes that is not itself a settings revision
    or a probe epoch (which carry their own actor and reason): a requested
    rescore, a rejection, and round actions such as republishing a commitment
    or releasing a lease. ``subject`` is the submission id, ``round:{n}``, or
    another stable key for what was acted on.
    """

    __tablename__ = "generator_operator_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("generator_operator_actions_subject_idx", "subject", "created_at"),
    )


class GeneratorRun(Base):
    """One evaluation of a submission on fresh secret seeds.

    Created when the submission is leased: ``seeds`` (32-byte hex, never
    reused), the probe epoch, and the panel snapshot are fixed here, so the
    scorer cannot choose any of them. Lifecycle: ``leased`` -> ``scored`` |
    ``invalid`` | ``insufficient_panel`` | ``copy``, or ``abandoned`` when its
    lease expires and the submission is leased again on new seeds.
    """

    __tablename__ = "generator_runs"

    run_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        nullable=False,
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    seeds: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    probe_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    cases_per_seed: Mapped[int] = mapped_column(Integer, nullable=False)
    panel: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str | None] = mapped_column(Text)
    score: Mapped[float | None] = mapped_column(Float)
    score_summary: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    evaluation: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    panel_results: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    scorer_version: Mapped[str | None] = mapped_column(Text)
    leased_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["probe_epoch"], ["generator_probe_epochs.epoch"]),
        CheckConstraint(
            "status IN ('leased', 'scored', 'qualified', 'invalid', "
            "'insufficient_panel', 'copy', 'abandoned')",
            name="generator_runs_status_check",
        ),
        CheckConstraint(
            "(status = 'leased') = (finished_at IS NULL)",
            name="generator_runs_finished_check",
        ),
        CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL)",
            name="generator_runs_score_check",
        ),
        CheckConstraint(
            "cases_per_seed BETWEEN 8 AND 80", name="generator_runs_cases_check"
        ),
        Index("generator_runs_submission_idx", "submission_id", text("leased_at DESC")),
        Index(
            "generator_runs_scored_idx",
            "finished_at",
            postgresql_where=text("status = 'scored'"),
        ),
    )


class GeneratorProbeResult(Base):
    """A submission's case fingerprints on one probe epoch's seed."""

    __tablename__ = "generator_probe_results"

    submission_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        primary_key=True,
    )
    epoch: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        nullable=False,
    )
    fingerprints: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["epoch"], ["generator_probe_epochs.epoch"]),
        ForeignKeyConstraint(["run_id"], ["generator_runs.run_id"], ondelete="CASCADE"),
        Index("generator_probe_results_epoch_idx", "epoch"),
    )


class GeneratorCaseVerdict(Base):
    """The judged outcome of one case in one seed's pack of a scored run.

    ``fingerprint`` is the case's content identity; the first scored run that
    emits a fingerprint holds its credit and later repeats score as
    ``duplicate``.
    """

    __tablename__ = "generator_case_verdicts"

    run_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        primary_key=True,
    )
    seed_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    panel_size: Mapped[int] = mapped_column(Integer, nullable=False)
    solvers: Mapped[int] = mapped_column(Integer, nullable=False)
    solver_owners: Mapped[int] = mapped_column(Integer, nullable=False)
    mean_score: Mapped[float] = mapped_column(Float, nullable=False)
    champion_failed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    credit: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["run_id"], ["generator_runs.run_id"], ondelete="CASCADE"),
        CheckConstraint(
            "status IN ('discriminating', 'trivial', 'unsolved', 'duplicate')",
            name="generator_case_verdicts_status_check",
        ),
        CheckConstraint(
            "fingerprint ~ '^[0-9a-f]{64}$'",
            name="generator_case_verdicts_fingerprint_check",
        ),
        Index("generator_case_verdicts_fingerprint_idx", "fingerprint"),
    )


class GeneratorRound(Base):
    """One round of the agent x generator matrix, keyed on the chain epoch.

    ``first_epoch_index`` is the subnet epoch the round opens at; it spans
    ``epochs_per_round`` epochs from there. Indexes continue from the latest
    round whatever the cadence, so they stay monotonic in time across an
    ``epochs_per_round`` change (``generator_rounds.round_clock``). A round is
    ``committed`` (its secret drawn and ``commitment`` published) at least one
    round before it opens; at the epoch boundary it ``generating`` (columns
    and panel frozen, ``seed`` derived from the secret and the open block),
    then ``running`` once the scorer posts the round dataset, ``scoring``
    when the round closes, and ``scored``. A round that cannot finish is
    ``void`` with a reason. A round that would only repeat the last scored
    round is ``skipped`` when it opens (``generation.skipped_unchanged``
    names the scored round it carries forward): no dataset, no panel runs.
    ``secret`` and the dataset are private until ``revealed_at`` (the
    privacy window).
    """

    __tablename__ = "generator_rounds"

    round_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    epochs_per_round: Mapped[int] = mapped_column(Integer, nullable=False)
    first_epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    commitment: Mapped[str] = mapped_column(Text, nullable=False)
    committed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    committed_epoch_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    commitment_publication: Mapped[str] = mapped_column(Text, nullable=False)
    commitment_published_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    commitment_error: Mapped[str | None] = mapped_column(Text)
    open_epoch_index: Mapped[int | None] = mapped_column(BigInteger)
    open_block: Mapped[int | None] = mapped_column(BigInteger)
    open_block_hash: Mapped[str | None] = mapped_column(Text)
    opened_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    seed: Mapped[str | None] = mapped_column(Text)
    settings_revision: Mapped[int | None] = mapped_column(Integer)
    cases_per_column: Mapped[int | None] = mapped_column(Integer)
    # The bench contract the round runs at, frozen when it opens (NULL before,
    # or for a round voided at opening). See generator_rounds.round_bench_version.
    bench_version: Mapped[int | None] = mapped_column(Integer)
    columns: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    panel: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    lease_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    generation: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    dataset_sha256: Mapped[str | None] = mapped_column(Text)
    dataset_bytes: Mapped[bytes | None] = mapped_column(LargeBinary)
    column_cases: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    score: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    scorer_version: Mapped[str | None] = mapped_column(Text)
    scored_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)
    revealed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    # The frontier lifecycle of a scored round (generator_frontier): oracle
    # results, attestations, sampled audits, and the pre-frontier column
    # scores. Null when the round had no frontier candidates or frontier
    # scoring was off when it scored.
    frontier: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)

    __table_args__ = (
        CheckConstraint(
            "status IN ('committed', 'generating', 'running', 'scoring', "
            "'scored', 'skipped', 'void')",
            name="generator_rounds_status_check",
        ),
        CheckConstraint(
            "commitment ~ '^[0-9a-f]{64}$' AND octet_length(secret) = 32",
            name="generator_rounds_commitment_check",
        ),
        CheckConstraint(
            "commitment_publication IN ('pending', 'published', 'failed', 'disabled')",
            name="generator_rounds_publication_check",
        ),
        CheckConstraint(
            "(status <> 'committed' OR seed IS NULL) AND "
            "(seed IS NOT NULL OR status IN ('committed', 'void'))",
            name="generator_rounds_seed_check",
        ),
        CheckConstraint(
            "(dataset_sha256 IS NULL) = (dataset_bytes IS NULL) AND "
            "(dataset_sha256 IS NULL OR "
            "dataset_sha256 = encode(sha256(dataset_bytes), 'hex'))",
            name="generator_rounds_dataset_check",
        ),
        CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL)",
            name="generator_rounds_lease_check",
        ),
        CheckConstraint(
            "(status = 'void') = (void_reason IS NOT NULL)",
            name="generator_rounds_void_check",
        ),
        CheckConstraint(
            "bench_version IS NULL OR bench_version >= 13",
            name="generator_rounds_bench_version_check",
        ),
        Index(
            "generator_rounds_dataset_idx",
            "dataset_sha256",
            postgresql_where=text("dataset_sha256 IS NOT NULL"),
        ),
        Index("generator_rounds_first_epoch_idx", "first_epoch_index"),
    )


class GeneratorRoundResult(Base):
    """One panel agent's signed results on a round dataset.

    Written by the validator that held the agent's ``generator_round`` ticket;
    the first accepted result per (round, agent) is the one the matrix uses.
    """

    __tablename__ = "generator_round_results"

    round_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    results: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    answered: Mapped[int] = mapped_column(Integer, nullable=False)
    faulted: Mapped[int] = mapped_column(Integer, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["round_index"], ["generator_rounds.round_index"], ondelete="CASCADE"
        ),
    )


class GeneratorRoundAttempt(Base):
    """One validator lease of a round panel run, kept for diagnosis.

    The lease itself is the agent's ``validator_tickets`` row with purpose
    ``generator_round``; this row records which validator took it and how it
    ended, so a stuck panel agent can be traced without reading tickets.
    """

    __tablename__ = "generator_round_attempts"

    round_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), primary_key=True
    )
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    # ``panel`` for a panel agent's run, ``oracle`` for the frontier oracle's
    # run on a scored round's unsolved cases.
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="panel")

    __table_args__ = (
        ForeignKeyConstraint(
            ["round_index"], ["generator_rounds.round_index"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "kind IN ('panel', 'oracle')",
            name="generator_round_attempts_kind_check",
        ),
        CheckConstraint(
            "status IN ('leased', 'completed', 'failed')",
            name="generator_round_attempts_status_check",
        ),
        Index("generator_round_attempts_round_idx", "round_index", "agent_id"),
    )


class GeneratorRoundCommitmentPublication(Base):
    """One validator's publication of a committed round's seed commitment.

    Platform elects a few validators per committed round (see
    ``generator_rounds.elect_commitment_publishers``) to publish
    ``dgr1:{round}:{commitment}`` with ``Commitments.set_commitment`` from
    their own Pylon identity. A row is ``claimed`` when Platform hands the
    job out, then ``confirmed`` (the validator read the value back on chain at
    ``block_number``) or ``failed``. A claim with no report after
    ``claim_expires_at`` no longer holds an election slot.
    """

    __tablename__ = "generator_round_commitment_publications"

    round_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    commitment: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    claim_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    reported_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    extrinsic_hash: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        ForeignKeyConstraint(
            ["round_index"], ["generator_rounds.round_index"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "status IN ('claimed', 'confirmed', 'failed')",
            name="publication_status_check",
        ),
        CheckConstraint(
            "status <> 'confirmed' OR block_number IS NOT NULL",
            name="publication_block_check",
        ),
    )


class GeneratorRoundCaseVerdict(Base):
    """One case of one column of a scored round.

    The fingerprint registry rounds share with qualification: a case a scored
    round already holds scores as ``duplicate`` in every later round.
    """

    __tablename__ = "generator_round_case_verdicts"

    round_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    column_id: Mapped[str] = mapped_column(Text, primary_key=True)
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    panel_size: Mapped[int] = mapped_column(Integer, nullable=False)
    solvers: Mapped[int] = mapped_column(Integer, nullable=False)
    solver_owners: Mapped[int] = mapped_column(Integer, nullable=False)
    mean_score: Mapped[float] = mapped_column(Float, nullable=False)
    champion_failed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    credit: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["round_index"], ["generator_rounds.round_index"], ondelete="CASCADE"
        ),
        CheckConstraint(
            "status IN ('discriminating', 'trivial', 'unsolved', 'duplicate', "
            "'insufficient_panel', 'frontier')",
            name="generator_round_case_verdicts_status_check",
        ),
        Index("generator_round_case_verdicts_fingerprint_idx", "fingerprint"),
        Index(
            "generator_round_case_verdicts_submission_idx",
            "submission_id",
            "round_index",
        ),
    )


class GeneratorPrescreen(Base):
    """One pre-screen batch (:mod:`ditto.api_server.generator_prescreens`).

    Never-scored generators' packs on a fresh secret seed,
    ``cases_per_column`` cases each, run by a small panel while no round needs
    it. Indexes start at ``PRESCREEN_INDEX_BASE`` (2**40), far above any
    chain-epoch round index, so the scorer and validator wire protocols, which
    carry a round index, route a pre-screen apart from a round. A pre-screen
    is never paid and never on the ledger. Lifecycle: ``generating`` ->
    ``running`` -> ``scoring`` -> ``scored``, or ``void`` with a reason; a
    batch not scored by ``expires_at`` is void.
    """

    __tablename__ = "generator_prescreens"

    prescreen_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # ``prescreen``, or ``single_pass`` (ditto.api_server.generator_single_pass).
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="prescreen")
    status: Mapped[str] = mapped_column(Text, nullable=False)
    seed: Mapped[str] = mapped_column(Text, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    cases_per_column: Mapped[int] = mapped_column(Integer, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    columns: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    panel: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    lease_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    generation: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    dataset_sha256: Mapped[str | None] = mapped_column(Text)
    dataset_bytes: Mapped[bytes | None] = mapped_column(LargeBinary)
    column_cases: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    score: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    # A single pass's oracle checks by column id: the case ids last asked, the
    # answers so far (case id -> attested), and each accepted run's receipt.
    oracle: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    scorer_version: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('prescreen', 'single_pass')",
            name="generator_prescreens_kind_check",
        ),
        CheckConstraint(
            "prescreen_index >= 1099511627776",
            name="generator_prescreens_index_check",
        ),
        CheckConstraint(
            "status IN ('generating', 'running', 'scoring', 'scored', 'void')",
            name="generator_prescreens_status_check",
        ),
        CheckConstraint(
            "cases_per_column BETWEEN 8 AND 80",
            name="generator_prescreens_cases_check",
        ),
        CheckConstraint(
            "(status = 'void') = (void_reason IS NOT NULL)",
            name="generator_prescreens_void_reason_check",
        ),
        Index("generator_prescreens_status_idx", "status"),
    )


class GeneratorPrescreenAttempt(Base):
    """One validator lease of a pre-screen panel run, kept for diagnosis
    (the pre-screen twin of :class:`GeneratorRoundAttempt`)."""

    __tablename__ = "generator_prescreen_attempts"

    prescreen_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), primary_key=True
    )
    slot_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    # Set for a frontier oracle run on that column of a scored single pass.
    column_id: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        ForeignKeyConstraint(
            ["prescreen_index"],
            ["generator_prescreens.prescreen_index"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('leased', 'completed', 'failed')",
            name="generator_prescreen_attempts_status_check",
        ),
    )


class GeneratorPrescreenResult(Base):
    """One panel agent's signed results on a pre-screen dataset (the
    pre-screen twin of :class:`GeneratorRoundResult`)."""

    __tablename__ = "generator_prescreen_results"

    prescreen_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_deadline: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    results: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    answered: Mapped[int] = mapped_column(Integer, nullable=False)
    faulted: Mapped[int] = mapped_column(Integer, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["prescreen_index"],
            ["generator_prescreens.prescreen_index"],
            ondelete="CASCADE",
        ),
    )


class DuelingSeason(Base):
    """One dueling-bench season: the frozen generator set of bench v16+ runs.

    A season opens at a generator-round boundary (``season_index`` is the
    round it opens on) and spans ``rounds_per_season`` rounds. Its 32-byte
    ``secret`` is drawn and ``commitment`` published while the season is
    ``committed``, before its anchor block (the opening round's open block)
    exists; at ``open`` Platform derives ``season_seed`` from the secret and
    the anchor and freezes up to five generator ``columns``. A season belongs
    to one ``bench_version`` and never spans an activation; ``shadow`` seasons
    run for the desired version of an open rollout. ``secret`` and
    ``season_seed`` are Platform-only until ``revealed_at``.

    See ``research/dittobench-datagen/docs/dueling-bench.md`` section 7.6.
    """

    __tablename__ = "dueling_seasons"

    id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    season_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    shadow: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    commitment: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    committed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    rounds_per_season: Mapped[int] = mapped_column(Integer, nullable=False)
    settings_revision: Mapped[int | None] = mapped_column(Integer)
    anchor_block: Mapped[int | None] = mapped_column(BigInteger)
    anchor_block_hash: Mapped[str | None] = mapped_column(Text)
    season_seed: Mapped[str | None] = mapped_column(Text)
    columns: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    opened_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    closes_at_round: Mapped[int | None] = mapped_column(BigInteger)
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    close_epoch_index: Mapped[int | None] = mapped_column(BigInteger)
    reveal_at_epoch: Mapped[int | None] = mapped_column(BigInteger)
    revealed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    void_reason: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    rotation_requested_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    rotation_immediate: Mapped[bool | None] = mapped_column(Boolean)
    rotation_actor: Mapped[str | None] = mapped_column(Text)
    rotation_reason: Mapped[str | None] = mapped_column(Text)
    # On-chain ``dds1:{season_index}:{commitment}`` publication by elected
    # validators (``dueling_season_commitments``): ``pending`` while the season
    # is committed and ``onchain_commitment`` is on, then ``published`` (at
    # least one validator confirmed it), ``failed`` (none before the season
    # left ``committed``) or ``disabled``. ``commitment_block`` and
    # ``commitment_extrinsic_hash`` are the first confirmed publication's.
    commitment_publication: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="disabled"
    )
    commitment_published_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    commitment_block: Mapped[int | None] = mapped_column(BigInteger)
    commitment_extrinsic_hash: Mapped[str | None] = mapped_column(Text)
    commitment_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "bench_version", "season_index", name="dueling_seasons_index_key"
        ),
        CheckConstraint(
            "commitment_publication IN ('pending', 'published', 'failed', 'disabled')",
            name="dueling_seasons_commitment_publication_check",
        ),
        # A floor, never an enumeration: every later bench version duels too.
        CheckConstraint("bench_version >= 16", name="dueling_seasons_bench_floor"),
        CheckConstraint(
            "status IN ('committed', 'open', 'closed', 'revealed', 'void')",
            name="dueling_seasons_status_check",
        ),
        CheckConstraint(
            "commitment ~ '^[0-9a-f]{64}$' AND octet_length(secret) = 32",
            name="dueling_seasons_commitment_check",
        ),
        CheckConstraint(
            "season_index >= 0 AND rounds_per_season BETWEEN 1 AND 48",
            name="dueling_seasons_index_check",
        ),
        CheckConstraint(
            "(status <> 'committed' OR season_seed IS NULL) AND "
            "(season_seed IS NOT NULL OR status IN ('committed', 'void'))",
            name="dueling_seasons_seed_check",
        ),
        CheckConstraint(
            "season_seed IS NULL OR (season_seed ~ '^[0-9a-f]{64}$' AND "
            "anchor_block_hash IS NOT NULL AND columns IS NOT NULL)",
            name="dueling_seasons_open_check",
        ),
        CheckConstraint(
            "(status = 'void') = (void_reason IS NOT NULL)",
            name="dueling_seasons_void_check",
        ),
        CheckConstraint(
            "(status = 'revealed') = (revealed_at IS NOT NULL)",
            name="dueling_seasons_reveal_check",
        ),
        CheckConstraint(
            "(rotation_requested_at IS NULL) = (rotation_reason IS NULL) AND "
            "(rotation_requested_at IS NULL) = (rotation_actor IS NULL)",
            name="dueling_seasons_rotation_check",
        ),
        # One live season per bench version: at most one committed and at
        # most one open at a time.
        Index(
            "dueling_seasons_one_open_idx",
            "bench_version",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index(
            "dueling_seasons_one_committed_idx",
            "bench_version",
            unique=True,
            postgresql_where=text("status = 'committed'"),
        ),
        Index("dueling_seasons_status_idx", "status", "season_index"),
    )


class DuelingSeasonCommitmentPublication(Base):
    """One validator's publication of a committed dueling season's commitment.

    The dueling twin of :class:`GeneratorRoundCommitmentPublication`: Platform
    elects a few validators advertising ``season_commitments`` to publish
    ``dds1:{season_index}:{commitment}`` with ``Commitments.set_commitment``.
    A row is ``claimed`` when the job is handed out, then ``confirmed`` (read
    back on chain at ``block_number``) or ``failed``.
    """

    __tablename__ = "dueling_season_commitment_publications"

    season_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    validator_hotkey: Mapped[str] = mapped_column(Text, primary_key=True)
    commitment: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    claim_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    reported_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    extrinsic_hash: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        ForeignKeyConstraint(["season_id"], ["dueling_seasons.id"], ondelete="CASCADE"),
        CheckConstraint(
            "status IN ('claimed', 'confirmed', 'failed')",
            name="season_publication_status_check",
        ),
        CheckConstraint(
            "status <> 'confirmed' OR block_number IS NOT NULL",
            name="season_publication_block_check",
        ),
    )


class DuelingSeasonBattery(Base):
    """One candidate generator's season qualification battery.

    Before a season opens, every candidate column (eligibility rules 1, 2 and
    4) runs ``DUELING_BATTERY_SEEDS`` fresh secret seeds at the slice column
    size plus a determinism re-run on the trusted generator scorer. Only a
    ``passed`` candidate can be pinned; one failure excludes it from the
    season. ``seeds`` are Platform-private and never served to a miner.
    """

    __tablename__ = "dueling_season_batteries"

    season_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    tree_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    seeds: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    grading_bench_version: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    scorer_version: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(["season_id"], ["dueling_seasons.id"], ondelete="CASCADE"),
        CheckConstraint(
            "status IN ('pending', 'leased', 'passed', 'failed')",
            name="dueling_season_batteries_status_check",
        ),
        CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL) AND "
            "(status <> 'leased' OR lease_id IS NOT NULL)",
            name="dueling_season_batteries_lease_check",
        ),
        CheckConstraint(
            "status <> 'passed' OR grading_bench_version >= 15",
            name="dueling_season_batteries_policy_check",
        ),
        CheckConstraint(
            "attempts >= 0", name="dueling_season_batteries_attempts_check"
        ),
        Index("dueling_season_batteries_status_idx", "status", "season_id"),
    )


class DuelingSlicePreparation(Base):
    """One run's generator slice: the private half of a bench v16+ dataset.

    Keyed ``(season_id, run_seed)``: every lease of the same seed in a season
    (quorum validators, re-leases, retries, CRN participants) reuses the same
    bytes, and existing pinned bytes always win. A missing slice reserves a
    ``pending`` row in its own transaction and the lease answers 503 with
    ``Retry-After``; the trusted generator scorer leases it, builds the slice,
    and posts the canonical ``dittobench-dueling-slice/v1`` bytes with their
    SHA-256. ``slice_bytes`` stay in Platform-private storage until every
    contributing generator's source is released and the dispute window has
    passed; after that only ``slice_sha256`` is kept (``bytes_pruned_at``).
    Bytes no longer needed for live scoring may instead move to private object
    storage (``archive_key``, :mod:`ditto.api_server.dueling_slice_archive`).
    """

    __tablename__ = "dueling_slice_preparations"

    id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    season_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    slice_sha256: Mapped[str | None] = mapped_column(Text)
    slice_bytes: Mapped[bytes | None] = mapped_column(LargeBinary)
    columns: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT)
    error: Mapped[str | None] = mapped_column(Text)
    scorer_version: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    first_leased_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    bytes_pruned_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    retries: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    """Operator re-queues of a failed preparation; each restarts the lease's
    attempt cap while ``attempts`` keeps the whole history."""
    last_retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    last_retry_actor: Mapped[str | None] = mapped_column(Text)
    last_retry_reason: Mapped[str | None] = mapped_column(Text)
    archive_key: Mapped[str | None] = mapped_column(Text)
    """Private object holding the verified gzip copy; None until one was read
    back and matched ``slice_sha256``."""
    archive_raw_bytes: Mapped[int | None] = mapped_column(BigInteger)
    archive_stored_bytes: Mapped[int | None] = mapped_column(BigInteger)
    archive_verified_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    bytes_archived_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """When ``slice_bytes`` was cleared because the archive copy verified."""
    archive_restored_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    archive_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    """Consecutive failed archive attempts; 0 after a success."""
    archive_error: Mapped[str | None] = mapped_column(Text)
    archive_retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    __table_args__ = (
        UniqueConstraint(
            "season_id", "run_seed", name="dueling_slice_preparations_seed_key"
        ),
        CheckConstraint(
            "retries >= 0 AND (retries = 0) = (last_retry_at IS NULL)",
            name="dueling_slice_preparations_retries_check",
        ),
        ForeignKeyConstraint(["season_id"], ["dueling_seasons.id"], ondelete="CASCADE"),
        CheckConstraint("run_seed >= 0", name="dueling_slice_preparations_seed_check"),
        CheckConstraint(
            "status IN ('pending', 'leased', 'ready', 'failed')",
            name="dueling_slice_preparations_status_check",
        ),
        CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL) AND "
            "(status <> 'leased' OR lease_id IS NOT NULL)",
            name="dueling_slice_preparations_lease_check",
        ),
        CheckConstraint(
            "(status = 'ready') = (slice_sha256 IS NOT NULL) AND "
            "(status <> 'ready' OR slice_bytes IS NOT NULL "
            "OR bytes_pruned_at IS NOT NULL OR bytes_archived_at IS NOT NULL)",
            name="dueling_slice_preparations_ready_check",
        ),
        CheckConstraint(
            "(archive_key IS NULL) = (archive_verified_at IS NULL) AND "
            "(archive_key IS NULL) = (archive_raw_bytes IS NULL) AND "
            "(archive_key IS NULL) = (archive_stored_bytes IS NULL) AND "
            "(bytes_archived_at IS NULL OR "
            "(archive_key IS NOT NULL AND slice_bytes IS NULL))",
            name="dueling_slice_preparations_archive_check",
        ),
        CheckConstraint(
            "slice_sha256 IS NULL OR slice_sha256 ~ '^[0-9a-f]{64}$'",
            name="dueling_slice_preparations_digest_check",
        ),
        CheckConstraint(
            "slice_bytes IS NULL OR (octet_length(slice_bytes) BETWEEN 1 AND "
            "33554432 AND slice_sha256 = encode(sha256(slice_bytes), 'hex'))",
            name="dueling_slice_preparations_bytes_check",
        ),
        CheckConstraint(
            "attempts >= 0", name="dueling_slice_preparations_attempts_check"
        ),
        Index("dueling_slice_preparations_status_idx", "status", "created_at"),
    )


class DuelingSliceArchiveSettingsRevision(Base):
    """Append-only operator policy for moving old slice bytes out of Postgres."""

    __tablename__ = "dueling_slice_archive_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    max_slices_per_tick: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "mode IN ('off', 'dry_run', 'copy', 'archive')",
            name="dueling_slice_archive_settings_mode_check",
        ),
        CheckConstraint(
            "max_slices_per_tick BETWEEN 1 AND 200",
            name="dueling_slice_archive_settings_batch_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="dueling_slice_archive_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="dueling_slice_archive_settings_actor_check",
        ),
        UniqueConstraint(
            "parent_revision", name="dueling_slice_archive_settings_parent_key"
        ),
    )


class DuelingSliceArchiveState(Base):
    """The archiver's last tick (one row), readable from any API process."""

    __tablename__ = "dueling_slice_archive_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    last_tick_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    selected: Mapped[int] = mapped_column(Integer, nullable=False)
    copied: Mapped[int] = mapped_column(Integer, nullable=False)
    cleared: Mapped[int] = mapped_column(Integer, nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("id = 1", name="dueling_slice_archive_state_singleton"),
    )


class DatabaseDiskSample(Base):
    """Database size over time, and the database host's real free space.

    SQL cannot see the filesystem, so ``host`` rows come from a timer on the
    database VM (``roles/postgres``); Platform adds ``platform`` rows, which
    know only the database size.
    """

    __tablename__ = "database_disk_samples"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    database_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    filesystem_total_bytes: Mapped[int | None] = mapped_column(BigInteger)
    filesystem_available_bytes: Mapped[int | None] = mapped_column(BigInteger)
    wal_bytes: Mapped[int | None] = mapped_column(BigInteger)
    log_bytes: Mapped[int | None] = mapped_column(BigInteger)

    __table_args__ = (
        CheckConstraint(
            "source IN ('host', 'platform')", name="database_disk_samples_source_check"
        ),
        CheckConstraint(
            "source <> 'host' OR (filesystem_total_bytes > 0 AND "
            "filesystem_available_bytes BETWEEN 0 AND filesystem_total_bytes "
            "AND filesystem_total_bytes IS NOT NULL "
            "AND filesystem_available_bytes IS NOT NULL)",
            name="database_disk_samples_host_check",
        ),
        Index("database_disk_samples_source_idx", "source", "observed_at"),
    )


class GeneratorSourceRelease(Base):
    """When one paid or pinned generator's exact source becomes public.

    A miner generator's source goes public after the embargo when it was
    **paid** (earned generator weight in a ledger epoch) or **pinned** (held a
    column in a bench v16+ dueling season); one that was neither stays
    private (``dueling-bench.md`` section 2, "Delayed reproducibility";
    ``generator-competition.md``, "Privacy"). One row per paid or pinned
    submission, recomputed on every season tick:

    * ``pinned_release_at = max(revealed_at of the first season that pinned
      it, closed_at of the first season that pinned it + embargo_hours)``
    * ``paid_release_at = first_paid_at + embargo_hours``
    * ``notice_release_at = created_at + embargo_hours`` (the notice clock)
    * ``release_at = max(the earlier of the pinned and paid clocks that exist,
      notice_release_at)``: no source goes public less than the embargo after
      its row (its public countdown) first existed.

    ``release_reason`` records why the row exists (``pinned``, ``paid`` or
    ``pinned_and_paid``); a paid-only row has no season fields. ``release_at``
    is null while neither clock is known (the first pinning season is still
    open or unrevealed, and the generator was never paid or is held).
    ``released_at`` is set once, the first tick at or after ``release_at``
    while the source release policy is public; a released row never
    un-releases. The public default generator is already public and never
    gets a row.
    """

    __tablename__ = "generator_source_releases"

    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    owner_key: Mapped[str] = mapped_column(Text, nullable=False)
    tree_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    release_reason: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="pinned"
    )
    """Why the row exists: ``pinned``, ``paid`` or ``pinned_and_paid``."""
    bench_version: Mapped[int | None] = mapped_column(Integer)
    """Bench version of the first season that pinned it; null when only paid."""
    first_season_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    last_season_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True))
    seasons: Mapped[int] = mapped_column(Integer, nullable=False)
    """How many opened seasons pinned it (0 when only paid)."""
    first_closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    last_revealed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    first_paid_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """The first ledger epoch pin that paid it generator weight; once known,
    never moved later (a payment is a fact)."""
    first_paid_round_index: Mapped[int | None] = mapped_column(BigInteger)
    """The generator round whose column score that first payment used."""
    pinned_release_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    paid_release_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    notice_release_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """``created_at + embargo_hours``: the earliest the source may go public."""
    embargo_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    disclosure: Mapped[str] = mapped_column(Text, nullable=False)
    """The source release policy's disclosure when last computed."""
    release_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    scorer_version: Mapped[str | None] = mapped_column(Text)
    """The challenge-scorer revision that batteried (built) the pinned tree."""
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "bench_version IS NULL OR bench_version >= 16", name="bench_floor"
        ),
        CheckConstraint(
            "seasons >= 0 AND embargo_hours >= 0",
            name="counts_check",
        ),
        CheckConstraint(
            "released_at IS NULL OR release_at IS NOT NULL",
            name="generator_source_releases_released_check",
        ),
        CheckConstraint(
            "release_reason IN ('pinned', 'paid', 'pinned_and_paid')",
            name="reason_check",
        ),
        CheckConstraint(
            "(release_reason = 'paid' AND first_season_id IS NULL "
            "AND last_season_id IS NULL AND bench_version IS NULL AND seasons = 0 "
            "AND first_paid_at IS NOT NULL) "
            "OR (release_reason = 'pinned' AND first_season_id IS NOT NULL "
            "AND last_season_id IS NOT NULL AND bench_version IS NOT NULL "
            "AND seasons >= 1) "
            "OR (release_reason = 'pinned_and_paid' AND first_season_id IS NOT NULL "
            "AND last_season_id IS NOT NULL AND bench_version IS NOT NULL "
            "AND seasons >= 1 AND first_paid_at IS NOT NULL)",
            name="reason_shape",
        ),
        CheckConstraint(
            "first_paid_round_index IS NULL OR first_paid_round_index >= 0",
            name="paid_round_check",
        ),
        Index("generator_source_releases_release_idx", "released_at", "release_at"),
    )


class GeneratorPaymentReplayState(Base):
    """How far the generator payment replay has processed ledger epoch pins.

    Platform does not freeze who the generator ledger paid, so the source
    release sync replays each paying pin once and records first payments on
    ``generator_source_releases.first_paid_at``, in the same transaction that
    advances ``processed_through`` here. A later tick reads only the pins after
    it. ``history_fingerprint`` summarizes every replay input dated at or
    before ``processed_through``; when it changes (a late-committed pin or
    round, a backdated qualification, a cleared copy hold), or before the
    first run, the next tick replays the whole history once. One row.
    """

    __tablename__ = "generator_payment_replay_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    processed_through: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """``pinned_at`` of the latest ledger epoch pin replayed (paying or not)."""
    history_fingerprint: Mapped[str | None] = mapped_column(Text)
    paying_pins: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    """Paying pins replayed since the last full replay, that one included."""
    full_replays: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    last_full_replay_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True)
    )
    last_full_replay_reason: Mapped[str | None] = mapped_column(Text)
    """``initial`` (no watermark yet) or ``history_changed``."""
    last_full_replay_pins: Mapped[int | None] = mapped_column(Integer)
    last_full_replay_ms: Mapped[int | None] = mapped_column(Integer)
    last_advanced_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    """The last tick that replayed anything (full or incremental)."""
    last_advance_pins: Mapped[int | None] = mapped_column(Integer)
    last_advance_ms: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint(
            "paying_pins >= 0 AND full_replays >= 0",
            name="counts",
        ),
        CheckConstraint(
            "last_full_replay_reason IS NULL OR last_full_replay_reason IN "
            "('initial', 'history_changed')",
            name="reason",
        ),
    )


class AgentDistinctiveItems(Base):
    """Distinctive-item index of one artifact for the unreleased-copy signal.

    ``item_keys`` is the sorted set of item keys left after the packaged public
    corpus is removed (:mod:`ditto.api_server.distinctive_content`; the low
    three bits of each key carry its kind). Written at upload, or by the
    sentinel's backfill for artifacts uploaded before the index existed. A row
    with ``error`` set marks an artifact that could not be read, so it is never
    retried forever and never blocks evaluation of later uploads. Paths and
    text are deliberately not stored: evidence is re-extracted from the artifact
    for the few pairs an operator reads.
    """

    __tablename__ = "agent_distinctive_items"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    items_version: Mapped[str] = mapped_column(Text, nullable=False)
    item_keys: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
    )


class UnreleasedCopySignal(Base):
    """One evaluation of the unreleased-copy signal for one agent and version.

    Recorded by the sentinel in ``shadow`` mode: the score, the best matches
    with their release state, and ``path:line`` evidence on both sides. A
    shadow row never changes agent status, a hold, or a review. ``evidence`` is
    the operator-only payload :func:`ditto.db.queries.unreleased_copy.signal_payload`
    builds; it names other owners' unreleased files and is never public.
    """

    __tablename__ = "unreleased_copy_signals"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    signal_version: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    flagged: Mapped[bool] = mapped_column(Boolean, nullable=False)
    top_score: Mapped[float] = mapped_column(Float, nullable=False)
    top_matched_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    compared_agent_count: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        CheckConstraint(
            "mode IN ('shadow', 'enforce')", name="unreleased_copy_signals_mode_check"
        ),
        Index(
            "unreleased_copy_signals_flagged_idx",
            "signal_version",
            "flagged",
            "top_score",
        ),
    )


class GeneratorDistinctiveItems(Base):
    """Feature-key index of one generator submission for unreleased-copy checks.

    Mirrors :class:`AgentDistinctiveItems` for ``generator_submissions``:
    ``item_keys`` holds the sorted 64-bit keys left after removing the packaged
    generator starter-kit / datagen public corpus.
    """

    __tablename__ = "generator_distinctive_items"

    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    items_version: Mapped[str] = mapped_column(Text, nullable=False)
    item_keys: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        Index(
            "generator_distinctive_items_keys_gin_idx",
            "item_keys",
            postgresql_using="gin",
        ),
    )


class GeneratorUnreleasedCopySignal(Base):
    """One evaluation of the generator unreleased-copy signal (SN-520 / SN-479).

    Recorded in ``shadow`` or ``enforce`` mode. In ``enforce`` mode a flag
    places an operator review hold on the submission — never an auto-reject.
    """

    __tablename__ = "generator_unreleased_copy_signals"

    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    signal_version: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    flagged: Mapped[bool] = mapped_column(Boolean, nullable=False)
    top_score: Mapped[float] = mapped_column(Float, nullable=False)
    top_matched_submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    compared_submission_count: Mapped[int] = mapped_column(Integer, nullable=False)
    candidate_item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "mode IN ('shadow', 'enforce')",
            name="generator_unreleased_copy_signals_mode_check",
        ),
        Index(
            "generator_unreleased_copy_signals_flagged_idx",
            "signal_version",
            "flagged",
            "top_score",
        ),
    )


class CompetitionImprovementDaily(Base):
    """One UTC day of one bench version's competition frontier (measurement only).

    Written by :mod:`ditto.api_server.competition_improvement_job`. A day is
    ``closed`` once it is at least two days old; a closed row is never
    rewritten under the same ``metrics_version``, so it records what the
    frontier was rather than what a later re-score made it. ``backfilled``
    marks a row first written after its day had already closed. ``detail``
    holds the owner-deduplicated top-N, the day's new highs with their
    driver, and the release and fork agent ids that landed that day.
    """

    __tablename__ = "competition_improvement_daily"

    bench_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    metrics_version: Mapped[str] = mapped_column(Text, nullable=False)
    frontier_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    frontier_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    champion_agent_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    champion_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_n_mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_n_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    finalized_agent_count: Mapped[int] = mapped_column(Integer, nullable=False)
    new_high_count: Mapped[int] = mapped_column(Integer, nullable=False)
    releases_on_day: Mapped[int] = mapped_column(Integer, nullable=False)
    releases_to_date: Mapped[int] = mapped_column(Integer, nullable=False)
    forks_on_day: Mapped[int] = mapped_column(Integer, nullable=False)
    forks_to_date: Mapped[int] = mapped_column(Integer, nullable=False)
    thin_forks_to_date: Mapped[int] = mapped_column(Integer, nullable=False)
    embargo_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    disclosure: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    closed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    backfilled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class CompetitionSourceRelease(Base):
    """One exact-SHA public source handoff, as the improvement job last saw it."""

    __tablename__ = "competition_source_releases"

    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    metrics_version: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    released_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    embargo_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    disclosure: Mapped[str] = mapped_column(Text, nullable=False)
    base_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
    )


class CompetitionReleaseFork(Base):
    """One detected fork of one source release: lag, size of change and delta."""

    __tablename__ = "competition_release_forks"

    base_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    fork_agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    metrics_version: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    released_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    fork_uploaded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    lag_hours: Mapped[float] = mapped_column(Float, nullable=False)
    containment: Mapped[float | None] = mapped_column(Float, nullable=True)
    novel_fraction: Mapped[float | None] = mapped_column(Float, nullable=True)
    declared: Mapped[bool] = mapped_column(Boolean, nullable=False)
    thin: Mapped[bool] = mapped_column(Boolean, nullable=False)
    base_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    fork_composite: Mapped[float | None] = mapped_column(Float, nullable=True)
    delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    shared_seed_count: Mapped[int] = mapped_column(Integer, nullable=False)
    shared_seed_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["base_agent_id"], ["agents.agent_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["fork_agent_id"], ["agents.agent_id"], ondelete="CASCADE"
        ),
        Index("competition_release_forks_fork_idx", "fork_agent_id"),
    )


class UnreleasedCopySettingsRevision(Base):
    """Append-only, operator-audited mode and threshold of the unreleased-copy signal.

    No revision means ``shadow`` at the default threshold. ``enforce`` routes a
    flag on an agent uploaded after enforcement took effect into a copy-kind
    ATH hold for an operator ruling; it never rejects.
    """

    __tablename__ = "unreleased_copy_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "mode IN ('off', 'shadow', 'enforce')",
            name="unreleased_copy_settings_mode_check",
        ),
        CheckConstraint(
            "threshold > 0 AND threshold <= 100000",
            name="unreleased_copy_settings_threshold_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="unreleased_copy_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="unreleased_copy_settings_actor_check",
        ),
        UniqueConstraint("parent_revision", name="unreleased_copy_settings_parent_key"),
    )


# ---------------------------------------------------------------------------
# Ditto Edge shadow lane (SN-481). Opt-in Mac nodes hold public,
# content-addressed objects that Platform assigns and challenges. Shadow only:
# every ledger row is weight_eligible = false by constraint.
# ---------------------------------------------------------------------------


class EdgeLaneSettingsRevision(Base):
    """Append-only operator policy for the Ditto Edge shadow lane."""

    __tablename__ = "edge_lane_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="edge_lane_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64", name="edge_lane_settings_checksum_check"
        ),
        CheckConstraint(
            "parent_revision >= 0", name="edge_lane_settings_parent_revision_check"
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="edge_lane_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="edge_lane_settings_actor_check",
        ),
        UniqueConstraint(
            "scope", "parent_revision", name="edge_lane_settings_scope_parent_key"
        ),
    )


class EdgeLaneState(Base):
    """The lane's one row of secret state: the rendezvous placement salt.

    The salt keeps nodes from grinding device keys to land on objects they
    want. It is created once, never served, and changing it reshuffles every
    placement.
    """

    __tablename__ = "edge_lane_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    placement_salt: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="edge_lane_state_singleton_check"),
        CheckConstraint(
            "length(placement_salt) = 32", name="edge_lane_state_salt_length_check"
        ),
    )


class EdgeNode(Base):
    """One enrolled device, identified by its Ed25519 device key."""

    __tablename__ = "edge_nodes"

    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    public_key_hex: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    operator: Mapped[str] = mapped_column(Text, nullable=False)
    """The bound SN118 hotkey when its binding verified, else the node id."""
    hotkey_ss58: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_name: Mapped[str] = mapped_column(Text, nullable=False)
    client_version: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    """Self-reported machine labels. Shown to operators, never scored."""
    quota_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    strikes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    enrolled_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_poll_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint("node_id ~ '^edn_[0-9a-f]{32}$'", name="edge_nodes_id_check"),
        CheckConstraint(
            "public_key_hex ~ '^[0-9a-f]{64}$'", name="edge_nodes_public_key_check"
        ),
        CheckConstraint(
            "status IN ('active', 'suspended', 'retired')",
            name="edge_nodes_status_check",
        ),
        CheckConstraint("quota_bytes >= 0", name="edge_nodes_quota_check"),
        Index("edge_nodes_last_poll_idx", "last_poll_at"),
    )


class EdgeRequestNonce(Base):
    """Single-use request nonces, consumed by an atomic insert."""

    __tablename__ = "edge_request_nonces"

    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    nonce: Mapped[str] = mapped_column(Text, primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("edge_request_nonces_seen_idx", "seen_at"),)


class EdgeObject(Base):
    """A public, content-addressed object an operator ingested for the lane."""

    __tablename__ = "edge_objects"

    digest: Mapped[str] = mapped_column(Text, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_type: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    """Operator-side provenance (a share id, ``synthetic:N``). Never sent to nodes."""
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    revoke_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="edge_objects_digest_check"),
        CheckConstraint("size_bytes > 0", name="edge_objects_size_check"),
        CheckConstraint(
            "(revoked_at IS NULL) = (revoke_reason IS NULL)",
            name="edge_objects_revoke_reason_check",
        ),
    )


class EdgeAssignment(Base):
    """One node holding one object over one span of time.

    A node may be assigned the same object again after a release, so history
    is a row per span. At most one span per node and object is open.
    """

    __tablename__ = "edge_assignments"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    lease_expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    fill_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_filled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    acked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    released_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["node_id"], ["edge_nodes.node_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["digest"], ["edge_objects.digest"]),
        CheckConstraint("fill_count >= 0", name="edge_assignments_fill_count_check"),
        Index(
            "edge_assignments_open_key",
            "node_id",
            "digest",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        Index("edge_assignments_digest_idx", "digest"),
        Index("edge_assignments_node_idx", "node_id", "released_at"),
    )


class EdgeChallengeSlot(Base):
    """One secret challenge slot in one node's ledger window.

    A slot is drawn ``scheduled``. When it comes due it becomes ``issued``,
    with the challenge filled in, or ``missed`` (the node was away) or
    ``void`` (nothing to ask about). ``purpose`` is what was actually asked:
    a revoked slot with nothing revoked to ask about is recorded as the
    possession challenge it became.
    """

    __tablename__ = "edge_challenge_slots"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    window_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    due_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="scheduled")
    challenge_id: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    range_offset: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    range_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    nonce_hex: Mapped[str | None] = mapped_column(Text, nullable=True)
    issued_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    deadline_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    answered_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["node_id"], ["edge_nodes.node_id"], ondelete="CASCADE"),
        CheckConstraint(
            "purpose IN ('possession', 'retrieval', 'revoked')",
            name="edge_challenge_slots_purpose_check",
        ),
        CheckConstraint(
            "state IN ('scheduled', 'issued', 'missed', 'void')",
            name="edge_challenge_slots_state_check",
        ),
        CheckConstraint(
            "outcome IN ('pending', 'passed', 'failed', 'missed', 'refilled', "
            "'refused', 'refused_ok', 'violation', 'void')",
            name="edge_challenge_slots_outcome_check",
        ),
        CheckConstraint(
            "(state = 'issued') = (challenge_id IS NOT NULL)",
            name="edge_challenge_slots_issued_check",
        ),
        Index("edge_challenge_slots_node_window_idx", "node_id", "window_index"),
        Index("edge_challenge_slots_window_idx", "window_index"),
    )


class EdgeWindowClosure(Base):
    """Marks one ledger window scored. Insert-once, alongside its rows."""

    __tablename__ = "edge_window_closures"

    window_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    node_count: Mapped[int] = mapped_column(Integer, nullable=False)
    closed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class EdgeLedgerWindow(Base):
    """One node's score for one closed window. Hypothetical, never paid."""

    __tablename__ = "edge_ledger_windows"

    window_index: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    operator: Mapped[str] = mapped_column(Text, nullable=False)
    scheduled: Mapped[int] = mapped_column(Integer, nullable=False)
    passed: Mapped[int] = mapped_column(Integer, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, nullable=False)
    missed: Mapped[int] = mapped_column(Integer, nullable=False)
    refilled: Mapped[int] = mapped_column(Integer, nullable=False)
    refused: Mapped[int] = mapped_column(Integer, nullable=False)
    revocation_checks: Mapped[int] = mapped_column(Integer, nullable=False)
    revocation_violations: Mapped[int] = mapped_column(Integer, nullable=False)
    held_gib_hours: Mapped[float] = mapped_column(Float, nullable=False)
    availability: Mapped[float] = mapped_column(Float, nullable=False)
    eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    verified_units: Mapped[float] = mapped_column(Float, nullable=False)
    hypothetical_share: Mapped[float] = mapped_column(Float, nullable=False)
    reasons: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    computed_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(["window_index"], ["edge_window_closures.window_index"]),
        # The shadow pin. Paying from this lane takes a migration that drops it.
        CheckConstraint(
            "weight_eligible = false", name="edge_ledger_windows_shadow_only_check"
        ),
        Index("edge_ledger_windows_node_idx", "node_id", "window_index"),
    )


class AirdropRun(Base):
    """One Backroom airdrop run (SN-490), named forever by its idempotency key.

    Only ``completed_at`` may change after insert, once; a trigger refuses
    every other update, delete and truncate. ``mode`` records whether the
    run's executor could move anything: today only ``rehearsal`` executors
    exist.
    """

    __tablename__ = "airdrop_runs"

    run_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    asset: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    executor: Mapped[str] = mapped_column(Text, nullable=False)
    digest: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    recipient_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_airdrop_runs_idempotency_key"),
        CheckConstraint("asset IN ('alpha', 'ditto_credits')", name="asset"),
        CheckConstraint("mode IN ('rehearsal', 'live')", name="mode"),
        CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="digest"),
        CheckConstraint("length(trim(reason)) >= 8", name="reason"),
        CheckConstraint("length(trim(actor)) BETWEEN 1 AND 320", name="actor"),
        CheckConstraint("recipient_count BETWEEN 1 AND 1000", name="recipient_count"),
        CheckConstraint("total_amount > 0", name="total_amount"),
        Index("airdrop_runs_created_idx", "created_at"),
    )


class AirdropRecipient(Base):
    """One recipient of an airdrop run and its settlement state.

    The recipient's terms never change. Its status only moves forward:
    ``pending`` -> ``dispatching`` (committed before the executor is called)
    -> ``settled`` / ``failed`` / ``uncertain``, and ``uncertain`` may later
    reconcile to ``settled`` or ``failed``. A row that left ``pending`` is
    never sent again, which is what keeps a retry from paying twice.
    """

    __tablename__ = "airdrop_recipients"

    run_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipient_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    payee: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["run_id"], ["airdrop_runs.run_id"]),
        UniqueConstraint("recipient_key", name="uq_airdrop_recipients_recipient_key"),
        UniqueConstraint(
            "run_id", "kind", "address", name="uq_airdrop_recipients_run_address"
        ),
        CheckConstraint("kind IN ('wallet', 'account')", name="kind"),
        CheckConstraint("recipient_key ~ '^[0-9a-f]{64}$'", name="recipient_key"),
        CheckConstraint("amount > 0", name="amount"),
        CheckConstraint("position >= 0", name="position"),
        CheckConstraint(
            "status IN ('pending', 'dispatching', 'settled', 'failed', 'uncertain')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'pending') = (attempted_at IS NULL)", name="attempted"
        ),
        Index("airdrop_recipients_payee_idx", "payee", "status"),
    )


class ModelContextSettingsRevision(Base):
    """Append-only operator policy for the ``model_context`` (CPM) competition.

    Each revision stores the whole policy; ``ditto.api_models.model_context``
    has the bounds. An empty table resolves to ``mode=off``. The migration
    ``2026_11_18_add_model_context_competition`` owns the constraints.
    """

    __tablename__ = "model_context_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "scope = '*'",
            name="model_context_settings_scope_check",
        ),
        CheckConstraint(
            "length(checksum) = 64",
            name="model_context_settings_checksum_check",
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="model_context_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="model_context_settings_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_context_settings_actor_check",
        ),
        UniqueConstraint(
            "scope", "parent_revision", name="model_context_settings_scope_parent_key"
        ),
    )


class ModelContextSubmission(Base):
    """One model_context submission: a Hugging Face repo pinned at a revision.

    ``manifest_sha256`` is the digest of the exact ``cpm-manifest.json``
    bytes and matches the hotkey's on-chain ``dcpm1:`` commitment, whose
    block (``commitment_block``) is the submission's priority.
    ``weights_sha256`` is the canonical tensor-stream digest computed during
    screening; the earlier commitment block owns a shared digest.
    """

    __tablename__ = "model_context_submissions"

    submission_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    hf_repo: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    weights_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    commitment_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    mirror_repo: Mapped[str | None] = mapped_column(Text, nullable=True)
    screening_detail: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    screening_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    screening_lease_until: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(hotkey) BETWEEN 1 AND 64",
            name="model_context_submissions_hotkey",
        ),
        CheckConstraint(
            "length(hf_repo) BETWEEN 3 AND 200",
            name="model_context_submissions_hf_repo",
        ),
        CheckConstraint(
            "revision ~ '^[0-9a-f]{40}$'",
            name="model_context_submissions_revision",
        ),
        CheckConstraint(
            "manifest_sha256 ~ '^[0-9a-f]{64}$' AND "
            "(weights_sha256 IS NULL OR weights_sha256 ~ '^[0-9a-f]{64}$')",
            name="model_context_submissions_digests",
        ),
        CheckConstraint(
            "length(base_id) BETWEEN 1 AND 64",
            name="model_context_submissions_base",
        ),
        CheckConstraint(
            "kind IN ('lora', 'full')",
            name="model_context_submissions_kind",
        ),
        CheckConstraint(
            "status IN ('screening', 'queued', 'scored', 'rejected', 'superseded')",
            name="model_context_submissions_status",
        ),
        CheckConstraint(
            "commitment_block >= 0 AND total_bytes > 0 AND screening_attempts >= 0",
            name="model_context_submissions_counts",
        ),
        CheckConstraint(
            "reject_reason IS NULL OR length(reject_reason) <= 1000",
            name="model_context_submissions_reject_reason",
        ),
        CheckConstraint(
            "mirror_repo IS NULL OR length(mirror_repo) <= 200",
            name="model_context_submissions_mirror_repo",
        ),
        CheckConstraint(
            "(status = 'rejected') = (reject_reason IS NOT NULL)",
            name="model_context_submissions_rejected",
        ),
        CheckConstraint(
            "status IN ('screening', 'rejected') OR weights_sha256 IS NOT NULL",
            name="model_context_submissions_screened",
        ),
        Index(
            "model_context_submissions_hotkey_idx",
            "hotkey",
            text("created_at DESC"),
        ),
        Index("model_context_submissions_status_idx", "status", "created_at"),
        Index("model_context_submissions_weights_idx", "weights_sha256"),
        Index("model_context_submissions_manifest_idx", "manifest_sha256"),
    )


class ModelContextSeason(Base):
    """One scoring season: three public seeds from the open block's hash."""

    __tablename__ = "model_context_seasons"

    season: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    open_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    open_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    seeds: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    cpm_score_version: Mapped[int] = mapped_column(Integer, nullable=False)
    base_floors: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    closes_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "season >= 1",
            name="model_context_seasons_season",
        ),
        CheckConstraint(
            "open_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="model_context_seasons_block_hash",
        ),
        CheckConstraint(
            "open_block >= 0 AND bench_version >= 1 AND cpm_score_version >= 1",
            name="model_context_seasons_versions",
        ),
        CheckConstraint(
            "jsonb_typeof(seeds) = 'array' AND jsonb_array_length(seeds) = 3",
            name="model_context_seasons_seeds",
        ),
        CheckConstraint(
            "jsonb_typeof(base_floors) = 'object'",
            name="model_context_seasons_base_floors",
        ),
        CheckConstraint(
            "gpu_sku IS NULL OR length(gpu_sku) <= 64",
            name="model_context_seasons_gpu_sku",
        ),
        CheckConstraint(
            "closes_at > opened_at",
            name="model_context_seasons_window",
        ),
        # At most one open season.
        Index(
            "model_context_seasons_open_key",
            text("(closed_at IS NULL)"),
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
    )


class ModelContextRun(Base):
    """One scoring run of a submission (or, ``kind=reference``, of an
    unmodified base, whose score is that base's season floor)."""

    __tablename__ = "model_context_runs"

    run_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    base_id: Mapped[str] = mapped_column(Text, nullable=False)
    season: Mapped[int] = mapped_column(Integer, nullable=False)
    cpm_score_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    components: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    per_seed: Mapped[list | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)
    scorer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    scorer_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    fault: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('submission', 'reference')",
            name="model_context_runs_kind",
        ),
        CheckConstraint(
            "(kind = 'submission') = (submission_id IS NOT NULL)",
            name="model_context_runs_subject",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'scored', 'failed', 'abandoned')",
            name="model_context_runs_status",
        ),
        CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL) AND "
            "(score IS NULL OR (score >= 0 AND score <= 1))",
            name="model_context_runs_score",
        ),
        CheckConstraint(
            "(status = 'leased') = (lease_id IS NOT NULL) AND "
            "(lease_id IS NULL) = (lease_expires_at IS NULL)",
            name="model_context_runs_lease",
        ),
        CheckConstraint(
            "(status IN ('scored', 'failed', 'abandoned')) = (finished_at IS NOT NULL)",
            name="model_context_runs_finished",
        ),
        CheckConstraint(
            "attempts >= 0 AND cpm_score_version >= 1",
            name="model_context_runs_counts",
        ),
        CheckConstraint(
            "(fault IS NULL OR length(fault) <= 2000) AND "
            "(scorer_id IS NULL OR length(scorer_id) <= 120) AND "
            "(scorer_version IS NULL OR length(scorer_version) <= 64) AND "
            "(gpu_sku IS NULL OR length(gpu_sku) <= 64) AND "
            "length(base_id) BETWEEN 1 AND 64",
            name="model_context_runs_text_bounds",
        ),
        ForeignKeyConstraint(
            ["submission_id"],
            ["model_context_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(["season"], ["model_context_seasons.season"]),
        Index("model_context_runs_submission_idx", "submission_id", "season"),
        Index("model_context_runs_season_idx", "season", "status"),
        Index(
            "model_context_runs_pending_idx",
            "created_at",
            postgresql_where=text("status IN ('queued', 'leased')"),
        ),
        # One open run per submission and season, and per reference base and
        # season: enqueue_*_run's ON CONFLICT targets these.
        Index(
            "model_context_runs_open_submission_key",
            "submission_id",
            "season",
            unique=True,
            postgresql_where=text(
                "kind = 'submission' AND status IN ('queued', 'leased')"
            ),
        ),
        Index(
            "model_context_runs_open_reference_key",
            "season",
            "base_id",
            unique=True,
            postgresql_where=text(
                "kind = 'reference' AND status IN ('queued', 'leased')"
            ),
        ),
    )


class ModelContextOperatorAction(Base):
    """Append-only audit of operator writes on the model_context competition.

    One row per write that is not itself a settings revision: a forced season
    rotation (``subject`` ``season:{n}``), a rescore or a rejection
    (``subject`` the submission id). The migration
    ``2026_11_18_za_add_model_context_operator_actions`` owns the constraints.
    """

    __tablename__ = "model_context_operator_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict | None] = mapped_column(_NULLABLE_JSON_VARIANT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('rotate_season', 'rescore', 'reject')",
            name="model_context_operator_actions_action",
        ),
        CheckConstraint(
            "length(subject) BETWEEN 1 AND 120",
            name="model_context_operator_actions_subject",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_context_operator_actions_actor",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="model_context_operator_actions_reason",
        ),
        Index("model_context_operator_actions_subject_idx", "subject", "created_at"),
    )


class ModelContextScorerHeartbeat(Base):
    """The latest poll from each CPM scorer."""

    __tablename__ = "model_context_scorer_heartbeats"

    scorer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    scorer_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_poll: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(scorer_id) BETWEEN 1 AND 120 AND "
            "(scorer_version IS NULL OR length(scorer_version) <= 64) AND "
            "(gpu_sku IS NULL OR length(gpu_sku) <= 64) AND length(last_poll) <= 32",
            name="model_context_scorer_heartbeats_bounds",
        ),
    )


class HarnessMemoryObservation(Base):
    """One scored or failed run's harness memory, as the scorer measured it.

    SN-500 step 1: operator observability only. ``peak_bytes`` is the
    cgroup's ``memory.peak``; ``p50_bytes`` / ``p95_bytes`` are time-weighted
    percentiles of ``memory.current``. Reported unsigned by the validator with
    the score or the failed-ticket hand-back; one row per lease, upserted, so a
    replayed report never double-counts. Drives no policy; each agent's runs are
    published on its public pipeline without failure detail.
    The migration ``2026_11_22_add_harness_memory_observations`` owns it.
    """

    __tablename__ = "harness_memory_observations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    lease_issued_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    peak_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    p50_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    p95_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    sampled_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="CASCADE",
            name="harness_memory_observations_agent_fkey",
        ),
        UniqueConstraint(
            "agent_id",
            "bench_version",
            "validator_hotkey",
            "lease_issued_at",
            name="harness_memory_observations_lease_key",
        ),
        CheckConstraint(
            "outcome IN ('scored', 'failed')",
            name="outcome",
        ),
        CheckConstraint(
            "peak_bytes >= 0 AND p50_bytes >= 0 AND p95_bytes >= 0 "
            "AND samples >= 0 AND sampled_seconds >= 0",
            name="nonnegative",
        ),
        Index("harness_memory_observations_agent_idx", "agent_id", "recorded_at"),
    )


class FirstSeenLogEntry(Base):
    """Append-only, hash-chained, Ed25519-signed upload commitment (SN-521).

    Carries hashes and an opaque keyed owner commitment only — never source
    bytes, raw hotkeys, or raw coldkeys. Database triggers reject UPDATE,
    DELETE, and TRUNCATE.
    """

    __tablename__ = "first_seen_log_entries"

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    artifact_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    lane: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    tree_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_commitment: Mapped[str] = mapped_column(Text, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    prev_entry_hash: Mapped[str] = mapped_column(Text, nullable=False)
    entry_hash: Mapped[str] = mapped_column(Text, nullable=False)
    leaf_hash: Mapped[str] = mapped_column(Text, nullable=False)
    signer_key_id: Mapped[str] = mapped_column(Text, nullable=False)
    entry_signature: Mapped[str] = mapped_column(Text, nullable=False)
    backfilled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("seq >= 1", name="seq"),
        CheckConstraint("schema_version >= 1", name="schema_version"),
        CheckConstraint("lane IN ('agent', 'generator')", name="lane"),
        CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="source_sha256"),
        CheckConstraint(
            "tree_sha256 IS NULL OR tree_sha256 ~ '^[0-9a-f]{64}$'",
            name="tree_sha256",
        ),
        CheckConstraint("owner_commitment ~ '^[0-9a-f]{64}$'", name="owner_commitment"),
        CheckConstraint("prev_entry_hash ~ '^[0-9a-f]{64}$'", name="prev_entry_hash"),
        CheckConstraint("entry_hash ~ '^[0-9a-f]{64}$'", name="entry_hash"),
        CheckConstraint("leaf_hash ~ '^[0-9a-f]{64}$'", name="leaf_hash"),
        CheckConstraint("signer_key_id ~ '^[0-9a-f]{64}$'", name="signer_key_id"),
        CheckConstraint("entry_signature ~ '^[0-9a-f]{128}$'", name="entry_signature"),
        UniqueConstraint(
            "lane", "artifact_id", name="uq_first_seen_log_entries_lane_artifact"
        ),
        UniqueConstraint("entry_hash", name="uq_first_seen_log_entries_entry_hash"),
        UniqueConstraint("leaf_hash", name="uq_first_seen_log_entries_leaf_hash"),
        Index("ix_first_seen_log_entries_source_sha256", "source_sha256", "seq"),
        Index("ix_first_seen_log_entries_tree_sha256", "tree_sha256", "seq"),
        Index("ix_first_seen_log_entries_artifact_id", "artifact_id"),
    )


class FirstSeenCheckpoint(Base):
    """Append-only, hash-chained, Ed25519-signed periodic Merkle root (SN-521)."""

    __tablename__ = "first_seen_checkpoints"

    checkpoint_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tree_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    first_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    last_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    head_entry_hash: Mapped[str] = mapped_column(Text, nullable=False)
    merkle_root: Mapped[str] = mapped_column(Text, nullable=False)
    prev_checkpoint_hash: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint_hash: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    signer_key_id: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    chain_anchor_tx: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("checkpoint_id >= 1", name="id"),
        CheckConstraint("schema_version >= 1", name="schema_version"),
        CheckConstraint("tree_size >= 1", name="tree_size"),
        CheckConstraint("first_seq = 1 AND last_seq = tree_size", name="seq_range"),
        CheckConstraint("head_entry_hash ~ '^[0-9a-f]{64}$'", name="head_entry_hash"),
        CheckConstraint("merkle_root ~ '^[0-9a-f]{64}$'", name="merkle_root"),
        CheckConstraint(
            "prev_checkpoint_hash ~ '^[0-9a-f]{64}$'", name="prev_checkpoint_hash"
        ),
        CheckConstraint("checkpoint_hash ~ '^[0-9a-f]{64}$'", name="checkpoint_hash"),
        CheckConstraint("signer_key_id ~ '^[0-9a-f]{64}$'", name="signer_key_id"),
        CheckConstraint("signature ~ '^[0-9a-f]{128}$'", name="signature"),
        UniqueConstraint("tree_size", name="uq_first_seen_checkpoints_tree_size"),
        UniqueConstraint(
            "checkpoint_hash", name="uq_first_seen_checkpoints_checkpoint_hash"
        ),
        Index("ix_first_seen_checkpoints_published_at", "published_at"),
    )


class GammaRouteSettingsRevision(Base):
    """Append-only policy for the SN118 -> SN117 gamma-route controller.

    Shaped like :class:`BurnSettingsRevision`. The migration also rejects
    UPDATE and DELETE: "who switched routing to dry run, with which
    watermarks, and why" must stay answerable. See
    :mod:`ditto.api_models.gamma_route`.
    """

    __tablename__ = "gamma_route_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    settings: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("length(checksum) = 64", name="checksum"),
        CheckConstraint("parent_revision >= 0", name="parent_revision"),
        CheckConstraint("length(trim(reason)) >= 8", name="reason"),
        CheckConstraint("length(trim(actor)) BETWEEN 1 AND 120", name="actor"),
        UniqueConstraint("parent_revision"),
    )


class GammaRouteDecision(Base):
    """One audited gamma-route controller evaluation. Append-only.

    ``everyframe_used_usd`` doubles as the spend-rate series: the controller
    estimates Ditto's video spend from how that cumulative counter grew across
    recent rows. ``signing_request`` is the unsigned call a human would sign;
    Platform never signs it.
    """

    __tablename__ = "gamma_route_decisions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    block_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    spec_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    desired_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasons: Mapped[list] = mapped_column(_JSON_VARIANT, nullable=False)
    reserve_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    chain_reserve_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    everyframe_remaining_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    everyframe_used_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    spend_usd_per_hour: Mapped[float | None] = mapped_column(Float, nullable=True)
    accrual_usd_per_hour_per_bps: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    forecast_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    earliest_change_block: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    signing_request: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    evidence: Mapped[dict] = mapped_column(_JSON_VARIANT, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("mode IN ('off', 'dry_run')", name="mode"),
        CheckConstraint("action IN ('hold', 'would_set', 'error')", name="action"),
        CheckConstraint(
            "(action = 'would_set') = (signing_request IS NOT NULL)",
            name="signing_request",
        ),
        CheckConstraint("(action = 'error') = (error IS NOT NULL)", name="error"),
        Index("ix_gamma_route_decisions_created_at", "created_at"),
    )


WATCHER_EVENT_KINDS = (
    "observation",
    "decision",
    "miner_reply",
    "issue_filed",
    "job_dispatched",
    "review_requested",
    "skipped",
    "error",
)


class WatcherEvent(Base):
    """One self-reported subnet-watcher event. Append-only.

    An automated watcher (a Ditto workflow or Ditto Code job connected to the
    SN118 Backroom MCP) records what it observed, what it decided, and which
    external action it took: a miner reply, a filed GitHub issue, a dispatched
    coding job or a PR review request. ``actor`` is the Backroom operator whose
    OAuth grant the watcher used. Rows are telemetry for operators; they change
    no subnet state and prove nothing about the external system they describe.
    ``event_id`` is the caller's idempotency key and ``payload_sha256`` the
    canonical digest that decides whether a replay matches.
    """

    __tablename__ = "watcher_events"

    seq: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_repo: Mapped[str | None] = mapped_column(Text, nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict | None] = mapped_column(_JSON_VARIANT, nullable=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    client_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    redacted_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{kind}'" for kind in WATCHER_EVENT_KINDS) + ")",
            name="kind",
        ),
        CheckConstraint("length(trim(run_id)) BETWEEN 1 AND 200", name="run_id"),
        CheckConstraint(
            "(redacted_at IS NULL AND summary IS NOT NULL "
            "AND length(trim(summary)) BETWEEN 1 AND 4000) "
            "OR (redacted_at IS NOT NULL AND summary IS NULL)",
            name="summary",
        ),
        CheckConstraint(
            "(redacted_at IS NULL AND details IS NOT NULL) "
            "OR (redacted_at IS NOT NULL AND details IS NULL)",
            name="details",
        ),
        CheckConstraint("length(trim(actor)) >= 1", name="actor"),
        CheckConstraint("pr_number IS NULL OR pr_number > 0", name="pr_number"),
        CheckConstraint(
            "issue_number IS NULL OR issue_number > 0", name="issue_number"
        ),
        CheckConstraint(
            "external_url IS NULL OR external_url LIKE 'https://%'",
            name="external_url",
        ),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256"),
        UniqueConstraint("event_id"),
        Index("ix_watcher_events_run_id", "run_id", "seq"),
        Index("ix_watcher_events_kind", "kind", "seq"),
        Index("ix_watcher_events_recorded_at", "recorded_at"),
        Index("ix_watcher_events_actor_recorded_at", "actor", "recorded_at"),
        Index(
            "ix_watcher_events_dedupe_key",
            "dedupe_key",
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
        Index(
            "ix_watcher_events_agent_id",
            "agent_id",
            postgresql_where=text("agent_id IS NOT NULL"),
        ),
        Index(
            "ix_watcher_events_hotkey",
            "hotkey",
            postgresql_where=text("hotkey IS NOT NULL"),
        ),
    )


class ModelTrainingSettingsRevision(Base):
    """Append-only policy revisions for the ``model_training`` competition."""

    __tablename__ = "model_training_settings_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    settings: Mapped[dict[str, object]] = mapped_column(_JSON_VARIANT, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("scope = '*'", name="model_training_settings_scope_check"),
        CheckConstraint(
            "length(checksum) = 64", name="model_training_settings_checksum_check"
        ),
        CheckConstraint(
            "parent_revision >= 0",
            name="model_training_settings_parent_revision_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8", name="model_training_settings_reason_check"
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_training_settings_actor_check",
        ),
        UniqueConstraint(
            "scope", "parent_revision", name="model_training_settings_scope_parent_key"
        ),
    )


class ModelTrainingSubmission(Base):
    """One signed, committed Data + Declarative Recipe submission."""

    __tablename__ = "model_training_submissions"

    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    ditto_user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    ditto_link_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    hf_repo: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[str] = mapped_column(Text, nullable=False)
    manifest: Mapped[dict[str, object]] = mapped_column(_JSON_VARIANT, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    recipe: Mapped[dict[str, object] | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    canonical_recipe_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_dataset_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_bundle_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_role: Mapped[str] = mapped_column(Text, nullable=False)
    base_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    commitment_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dataset_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    example_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    release_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="private"
    )
    crowned_season: Mapped[int | None] = mapped_column(Integer, nullable=True)
    crowned_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    release_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    released_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    screening_detail: Mapped[dict[str, object] | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    screening_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    screening_lease_until: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # DITTO-3938 verification lanes.
    coldkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification_lane: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="retrain"
    )
    verification_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="not_required"
    )
    audit_selected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    attestation_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "length(hotkey) BETWEEN 1 AND 64", name="model_training_submissions_hotkey"
        ),
        CheckConstraint(
            "verification_lane IN ('retrain', 'optimistic', 'attested')",
            name="model_training_submissions_verification_lane",
        ),
        CheckConstraint(
            "verification_status IN "
            "('not_required', 'pending', 'verified', 'skipped', 'failed')",
            name="model_training_submissions_verification_status",
        ),
        Index(
            "model_training_submissions_attestation_run_key",
            "attestation_run_id",
            unique=True,
            postgresql_where=text("attestation_run_id IS NOT NULL"),
        ),
        CheckConstraint(
            "length(hf_repo) BETWEEN 3 AND 200",
            name="model_training_submissions_hf_repo",
        ),
        CheckConstraint(
            "revision ~ '^[0-9a-f]{40}$'", name="model_training_submissions_revision"
        ),
        CheckConstraint(
            "manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name="model_training_submissions_manifest_sha",
        ),
        CheckConstraint(
            "target_role IN ('executor', 'cpm', 'docpointer', 'tools_head')",
            name="model_training_submissions_role",
        ),
        CheckConstraint(
            "kind IN ('recipe_data', 'recipe_data_weights')",
            name="model_training_submissions_kind",
        ),
        CheckConstraint(
            "status IN ('screening', 'queued', 'scored', 'rejected', 'superseded')",
            name="model_training_submissions_status",
        ),
        CheckConstraint(
            "release_status IN ('private', 'embargoed', 'released')",
            name="model_training_submissions_release_status",
        ),
        CheckConstraint(
            "commitment_block >= 0 AND total_bytes > 0 "
            "AND dataset_bytes > 0 AND screening_attempts >= 0",
            name="model_training_submissions_counts",
        ),
        CheckConstraint(
            "(status = 'rejected') = (reject_reason IS NOT NULL)",
            name="model_training_submissions_rejected",
        ),
        CheckConstraint(
            "status IN ('screening', 'rejected') "
            "OR canonical_bundle_sha256 IS NOT NULL",
            name="model_training_submissions_screened",
        ),
        CheckConstraint(
            "(release_status = 'released') = (released_at IS NOT NULL)",
            name="model_training_submissions_released_ts",
        ),
        Index(
            "model_training_submissions_hotkey_idx",
            "hotkey",
            text("created_at DESC"),
        ),
        Index("model_training_submissions_status_idx", "status", "created_at"),
        Index("model_training_submissions_bundle_idx", "canonical_bundle_sha256"),
        Index("model_training_submissions_manifest_idx", "manifest_sha256"),
        Index("model_training_submissions_release_idx", "release_status", "release_at"),
    )


class ModelTrainingSeason(Base):
    """One commit-then-open season of the ``model_training`` competition."""

    __tablename__ = "model_training_seasons"

    season: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    open_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    open_block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    secret_commitment: Mapped[str] = mapped_column(Text, nullable=False)
    seeds: Mapped[list[int]] = mapped_column(_JSON_VARIANT, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    training_score_version: Mapped[int] = mapped_column(Integer, nullable=False)
    king_submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    king_scores: Mapped[dict[str, float]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=text("'{}'::jsonb")
    )
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Server secret behind secret_commitment; seeds the audit lottery and PoL
    # segment choice. Exposed only after the season closes.
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    closes_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint("season >= 1", name="model_training_seasons_season"),
        CheckConstraint(
            "open_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="model_training_seasons_block_hash",
        ),
        CheckConstraint(
            "secret_commitment ~ '^[0-9a-f]{64}$'",
            name="model_training_seasons_secret_commitment",
        ),
        CheckConstraint(
            "secret IS NULL OR secret ~ '^[0-9a-f]{64}$'",
            name="model_training_seasons_secret",
        ),
        Index(
            "model_training_seasons_open_key",
            text("(closed_at IS NULL)"),
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
    )


class ModelTrainingRun(Base):
    """One trusted GPU training+evaluation run (King reference or submission)."""

    __tablename__ = "model_training_runs"

    run_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    work_kind: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="train_and_eval"
    )
    verification: Mapped[dict[str, object] | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    submission_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        nullable=True,
    )
    base_id: Mapped[str] = mapped_column(Text, nullable=False)
    season: Mapped[int] = mapped_column(Integer, nullable=False)
    training_score_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    public_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    holdout_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    paired_z: Mapped[float | None] = mapped_column(Float, nullable=True)
    kl_tok: Mapped[float | None] = mapped_column(Float, nullable=True)
    recitation_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    merged_weights_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    components: Mapped[dict[str, object] | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    per_seed: Mapped[list[dict[str, object]] | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    scorer_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    scorer_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lease_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    fault: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('submission', 'reference')", name="model_training_runs_kind"
        ),
        CheckConstraint(
            "(kind = 'submission') = (submission_id IS NOT NULL)",
            name="model_training_runs_kind_submission",
        ),
        CheckConstraint(
            "status IN ('queued', 'leased', 'scored', 'verified', 'failed', "
            "'abandoned')",
            name="model_training_runs_status",
        ),
        CheckConstraint(
            "work_kind IN ('train_and_eval', 'eval_only', 'verify_spot_check', "
            "'verify_full_retrain')",
            name="model_training_runs_work_kind",
        ),
        CheckConstraint(
            "status <> 'verified' OR work_kind = 'verify_spot_check'",
            name="model_training_runs_verified_kind",
        ),
        CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL)",
            name="model_training_runs_scored",
        ),
        CheckConstraint(
            "(status = 'leased') = (lease_id IS NOT NULL)",
            name="model_training_runs_leased",
        ),
        CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL)",
            name="model_training_runs_lease_expiry",
        ),
        CheckConstraint(
            "(status IN ('scored', 'verified', 'failed', 'abandoned')) "
            "= (finished_at IS NOT NULL)",
            name="model_training_runs_finished",
        ),
        CheckConstraint("attempts >= 0", name="model_training_runs_attempts"),
        Index(
            "model_training_runs_open_submission_key",
            "submission_id",
            "season",
            unique=True,
            postgresql_where=text(
                "submission_id IS NOT NULL AND status IN ('queued', 'leased')"
            ),
        ),
        Index(
            "model_training_runs_open_reference_key",
            "season",
            "base_id",
            unique=True,
            postgresql_where=text(
                "kind = 'reference' AND status IN ('queued', 'leased')"
            ),
        ),
        Index(
            "model_training_runs_season_status_idx", "season", "status", "created_at"
        ),
    )


class ModelTrainingCreditCharge(Base):
    """Idempotent Ditto Credits admission fee record for a training submission."""

    __tablename__ = "model_training_credit_charges"

    charge_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    submission_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        nullable=False,
    )
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    ditto_user_id: Mapped[str] = mapped_column(Text, nullable=False)
    link_source: Mapped[str] = mapped_column(Text, nullable=False)
    amount_microusd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    external_receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="model_training_credit_charges_idem_key"
        ),
        CheckConstraint(
            "amount_microusd >= 0", name="model_training_credit_charges_amount"
        ),
        CheckConstraint(
            "status IN ('pending', 'charged', 'refund_pending', "
            "'refunded', 'failed', 'uncertain')",
            name="model_training_credit_charges_status",
        ),
        Index(
            "model_training_credit_charges_submission_idx",
            "submission_id",
            text("created_at DESC"),
        ),
    )


class ModelTrainingPenalty(Base):
    """Reproducibility-fraud cooldown on a hotkey and its owner coldkey."""

    __tablename__ = "model_training_penalties"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    coldkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    submission_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    until: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("submission_id", name="model_training_penalties_submission"),
        Index("model_training_penalties_hotkey_idx", "hotkey", text("until DESC")),
        Index("model_training_penalties_coldkey_idx", "coldkey", text("until DESC")),
    )


class ModelTrainingScorerHeartbeat(Base):
    """Latest poll from each trusted model_training GPU trainer/scorer."""

    __tablename__ = "model_training_scorer_heartbeats"

    scorer_id: Mapped[str] = mapped_column(Text, primary_key=True)
    scorer_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    gpu_sku: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_poll: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class ModelTrainingOperatorAction(Base):
    """Append-only operator audit trail for ``model_training`` actions."""

    __tablename__ = "model_training_operator_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('rotate_season', 'rescore', 'reject', 'crown')",
            name="model_training_operator_actions_action",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="model_training_operator_actions_reason",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_training_operator_actions_actor",
        ),
        Index(
            "model_training_operator_actions_subject_idx",
            "subject",
            text("created_at DESC"),
        ),
    )


class SubmissionFeeBuybackRevision(Base):
    """Append-only, operator-audited submission-fee buyback-and-burn policy."""

    __tablename__ = "submission_fee_buyback_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="off")
    buyback_burn_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    burn_action: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="burn_alpha"
    )
    include_readmissions: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    min_sweep_rao: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="100000000"
    )
    max_sweep_rao: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="10000000000"
    )
    max_slippage_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="200"
    )
    sweep_cadence_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="24"
    )
    target_netuid: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="118"
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "parent_revision >= 0",
            name="submission_fee_buyback_rev_parent_check",
        ),
        CheckConstraint(
            "mode IN ('off', 'shadow', 'enforce')",
            name="submission_fee_buyback_rev_mode_check",
        ),
        CheckConstraint(
            "buyback_burn_bps BETWEEN 0 AND 10000",
            name="submission_fee_buyback_rev_bps_check",
        ),
        CheckConstraint(
            "burn_action IN ('burn_alpha', 'recycle_alpha')",
            name="submission_fee_buyback_rev_burn_action_check",
        ),
        CheckConstraint(
            "min_sweep_rao >= 1 AND max_sweep_rao >= min_sweep_rao",
            name="submission_fee_buyback_rev_sweep_bounds_check",
        ),
        CheckConstraint(
            "max_slippage_bps BETWEEN 10 AND 1500",
            name="submission_fee_buyback_rev_slippage_check",
        ),
        CheckConstraint(
            "sweep_cadence_hours BETWEEN 1 AND 720",
            name="submission_fee_buyback_rev_cadence_check",
        ),
        CheckConstraint(
            "target_netuid >= 1",
            name="submission_fee_buyback_rev_netuid_check",
        ),
        CheckConstraint(
            "length(trim(reason)) >= 8",
            name="submission_fee_buyback_rev_reason_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_fee_buyback_rev_actor_check",
        ),
        UniqueConstraint(
            "parent_revision",
            name="submission_fee_buyback_rev_parent_key",
        ),
    )


class SubmissionFeeBuybackExecution(Base):
    """Immutable on-chain receipt of one submission-fee buyback-and-burn sweep."""

    __tablename__ = "submission_fee_buyback_executions"

    execution_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True, nullable=False
    )
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    burn_action: Mapped[str] = mapped_column(Text, nullable=False)
    target_netuid: Mapped[int] = mapped_column(Integer, nullable=False)
    tao_spent_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    alpha_burned_rao: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_hash: Mapped[str] = mapped_column(Text, nullable=False)
    extrinsic_index: Mapped[int] = mapped_column(Integer, nullable=False)
    extrinsic_hash: Mapped[str] = mapped_column(Text, nullable=False)
    executor_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "policy_revision >= 0",
            name="submission_fee_buyback_exec_policy_rev_check",
        ),
        CheckConstraint(
            "burn_action IN ('burn_alpha', 'recycle_alpha')",
            name="submission_fee_buyback_exec_burn_action_check",
        ),
        CheckConstraint(
            "target_netuid >= 1",
            name="submission_fee_buyback_exec_netuid_check",
        ),
        CheckConstraint(
            "tao_spent_rao >= 1",
            name="submission_fee_buyback_exec_tao_check",
        ),
        CheckConstraint(
            "alpha_burned_rao >= 1",
            name="submission_fee_buyback_exec_alpha_check",
        ),
        CheckConstraint(
            "block_number >= 1 AND extrinsic_index >= 0",
            name="submission_fee_buyback_exec_chain_pos_check",
        ),
        CheckConstraint(
            "executor_coldkey ~ '^[1-9A-HJ-NP-Za-km-z]{32,64}$'",
            name="submission_fee_buyback_exec_coldkey_check",
        ),
        CheckConstraint(
            "length(trim(note)) >= 4",
            name="submission_fee_buyback_exec_note_check",
        ),
        CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_fee_buyback_exec_actor_check",
        ),
        UniqueConstraint(
            "block_hash",
            "extrinsic_index",
            name="submission_fee_buyback_exec_chain_proof_key",
        ),
        Index(
            "submission_fee_buyback_exec_created_idx",
            text("created_at DESC"),
        ),
    )


class CathedralEvalSettings(Base):
    """The Cathedral eval offload knob: one row (``id = 1``), audited on change.

    ``mode`` is off by default; see ``docs/design/cathedral-eval-offload.md``
    §9 for the shadow → canary → cutover sequence. A missing row reads as the
    defaults.
    """

    __tablename__ = "cathedral_eval_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False, default="off")
    canary_agent_ids: Mapped[list[UUID]] = mapped_column(
        ARRAY(SaUUID(as_uuid=True)), nullable=False, default=list
    )
    max_concurrent_rooms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2
    )
    dedicated_hotel_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    validator_fallback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    fallback_after_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60
    )
    score_diff_z: Mapped[float] = mapped_column(Float, nullable=False, default=1.64)
    runner_policy: Mapped[dict | None] = mapped_column(
        _NULLABLE_JSON_VARIANT, nullable=True
    )
    shadow_sample_per_hour: Mapped[int] = mapped_column(
        Integer, nullable=False, default=4
    )
    replicates_per_agent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="cathedral_eval_settings_singleton_check"),
    )


class CathedralEvalSettingsAudit(Base):
    """One settings change: who, when, why, and the full before/after."""

    __tablename__ = "cathedral_eval_settings_audit"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    before: Mapped[dict] = mapped_column(JSONB, nullable=False)
    after: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class CathedralEvalLease(Base):
    """One Cathedral eval replicate lease: the public lease plus its status.

    The ``LeasePublic`` columns are exactly what validators read back to
    verify a bundle; ``runner_policy`` is the policy snapshot the lease was
    issued under (its digest is on the lease).
    """

    __tablename__ = "cathedral_eval_leases"

    lease_id: Mapped[str] = mapped_column(Text, primary_key=True)
    nonce_hex: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    screened_image_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False)
    seed_scope: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    dueling_season_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    dueling_slice_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    generator_round_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    replicate: Mapped[int] = mapped_column(Integer, nullable=False)
    issued_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    deadline: Mapped[int] = mapped_column(BigInteger, nullable=False)
    runner_policy_digest: Mapped[str] = mapped_column(Text, nullable=False)
    runner_policy: Mapped[dict] = mapped_column(JSONB, nullable=False)
    weight_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="issued")
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    worker_id: Mapped[str] = mapped_column(Text, nullable=False)
    runner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    """Platform-owned runner identity, ``cathedral-runner:<lease_id>``: the
    ``validator_hotkey`` of the lease's ``cathedral_eval`` ticket and grant."""
    grant_id: Mapped[UUID | None] = mapped_column(SaUUID(as_uuid=True), nullable=True)
    exchange_token_digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    """SHA-256 of the room's lease-scoped exchange bearer; null once revoked."""
    failure_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        ForeignKeyConstraint(["agent_id"], ["agents.agent_id"], ondelete="CASCADE"),
        Index("cathedral_eval_leases_status_idx", "status"),
        Index("cathedral_eval_leases_agent_idx", "agent_id", "created_at"),
        Index("cathedral_eval_leases_created_idx", "created_at"),
    )


class CathedralEvalLeaseRequeue(Base):
    """Audit log of manual operator requeues for failed/expired Cathedral leases."""

    __tablename__ = "cathedral_eval_lease_requeues"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    lease_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_status: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["lease_id"], ["cathedral_eval_leases.lease_id"], ondelete="CASCADE"
        ),
        Index("cathedral_eval_lease_requeues_agent_idx", "agent_id", "created_at"),
    )


class CathedralEvalAttestation(Base):
    """One submitted bundle, stored verbatim with Platform's verdict.

    Rejected bundles are stored too: the code and detail are the audit of why
    a replicate was quarantined. ``bundle_sha256`` is ``sha256(canonical_json
    (bundle))`` and is what validators report verdicts against.
    """

    __tablename__ = "cathedral_eval_attestations"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    lease_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    agent_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    bench_version: Mapped[int] = mapped_column(Integer, nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    bundle_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    bundle: Mapped[dict] = mapped_column(JSONB, nullable=False)
    platform_verdict: Mapped[str] = mapped_column(Text, nullable=False)
    rejection_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    verifier_package_version: Mapped[str] = mapped_column(Text, nullable=False)
    composite_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    composite_stderr_micros: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    cost_nano_usd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wall_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    hotel: Mapped[str | None] = mapped_column(Text, nullable=True)
    measurement: Mapped[str | None] = mapped_column(Text, nullable=True)
    tenancy: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["lease_id"], ["cathedral_eval_leases.lease_id"], ondelete="CASCADE"
        ),
        Index("cathedral_eval_attestations_agent_idx", "agent_id", "id"),
        Index("cathedral_eval_attestations_verdict_idx", "platform_verdict", "id"),
    )


class CathedralEvalValidatorVerdict(Base):
    """One validator's offline verdict on one bundle."""

    __tablename__ = "cathedral_eval_validator_verdicts"

    bundle_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    validator_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[str | None] = mapped_column(Text, nullable=True)
    protocol: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reported_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        PrimaryKeyConstraint(
            "bundle_sha256",
            "validator_hotkey",
            name="cathedral_eval_validator_verdicts_pkey",
        ),
        ForeignKeyConstraint(
            ["bundle_sha256"],
            ["cathedral_eval_attestations.bundle_sha256"],
            ondelete="CASCADE",
        ),
        Index(
            "cathedral_eval_validator_verdicts_hotkey_idx",
            "validator_hotkey",
            "reported_at",
        ),
    )


class PopiSettings(Base):
    """Singleton operator policy for SN118 Proof of Product Improvement (PoPI)."""

    __tablename__ = "popi_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    mode: Mapped[str] = mapped_column(Text, nullable=False, default="off")
    hybrid_popi_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5000
    )
    agent_popi_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=6400
    )
    generator_pobi_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1600
    )
    security_popi_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=800
    )
    gate_slice_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1200
    )
    contribution_popi_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    agent_target_active_credits: Mapped[float] = mapped_column(
        Float, nullable=False, default=10.0
    )
    generator_target_active_credits: Mapped[float] = mapped_column(
        Float, nullable=False, default=4.0
    )
    security_target_active_credits: Mapped[float] = mapped_column(
        Float, nullable=False, default=4.0
    )
    gate_target_active_submissions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5
    )
    min_burn_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    taper_curve: Mapped[str] = mapped_column(Text, nullable=False, default="power_law")
    taper_tau_days: Mapped[float] = mapped_column(Float, nullable=False, default=30.0)
    taper_power_p: Mapped[float] = mapped_column(Float, nullable=False, default=1.5)
    taper_half_life_days: Mapped[float] = mapped_column(
        Float, nullable=False, default=45.0
    )
    tier_credits_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=lambda: {"T1": 1.0, "T2": 3.0, "T3": 8.0}
    )
    gate_window_days: Mapped[int] = mapped_column(Integer, nullable=False, default=14)
    agent_gate_quality_floor: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.70
    )
    generator_gate_discrimination_floor: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.15
    )
    disable_continual_retests: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    disable_dueling_seasons: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    disable_top5_confirmations: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    single_pass_generator_gate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    council_loop_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sla_auto_credit_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    sla_auto_credit_wait_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=48, server_default=text("48")
    )
    sla_auto_credit_daily_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=25, server_default=text("25")
    )
    agent_stage1_quorum: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    security_target_repos: Mapped[list[str] | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    track_instructions: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    impact_thresholds: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    contribution_policy: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, default=None
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "sla_auto_credit_wait_hours BETWEEN 1 AND 720",
            name="popi_settings_sla_auto_credit_wait_hours_check",
        ),
        CheckConstraint(
            "sla_auto_credit_daily_cap BETWEEN 1 AND 500",
            name="popi_settings_sla_auto_credit_daily_cap_check",
        ),
    )


class PopiSettingsAudit(Base):
    """Append-only operator audit trail for PoPI settings mutations."""

    __tablename__ = "popi_settings_audit"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    before: Mapped[dict] = mapped_column(JSONB, nullable=False)
    after: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )


class PopiCapability(Base):
    """Public capability catalog: shipped features and rewarded ones not yet live."""

    __tablename__ = "popi_capabilities"

    slug: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    blog_post_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    track: Mapped[str] = mapped_column(Text, nullable=False)
    generator_semver: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="live", server_default=text("'live'")
    )
    # Set only when ``state`` is ``live``.
    shipped_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # The receipt whose shipping details this entry follows.
    receipt_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey("popi_receipts.receipt_id", name="popi_capabilities_receipt_fkey"),
        nullable=True,
    )
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "generator_semver IS NULL OR "
            "generator_semver ~ '^[0-9]+\\.[0-9]+\\.[0-9]+$'",
            name="popi_capabilities_generator_semver_check",
        ),
        CheckConstraint(
            "state IN ('confirmed', 'merged', 'live') "
            "AND (state = 'live') = (shipped_at IS NOT NULL)",
            name="popi_capabilities_state_check",
        ),
        Index("popi_capabilities_track_shipped_idx", "track", "shipped_at"),
    )


class PopiReceipt(Base):
    """Signed PoPI / PoBI receipt ledger row (zero private backend source)."""

    __tablename__ = "popi_receipts"

    receipt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    track: Mapped[str] = mapped_column(Text, nullable=False)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    submission_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    feature_slug: Mapped[str] = mapped_column(Text, nullable=False)
    feature_title: Mapped[str] = mapped_column(Text, nullable=False)
    feature_summary: Mapped[str] = mapped_column(Text, nullable=False)
    impact_tier: Mapped[str] = mapped_column(Text, nullable=False)
    blog_post_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    private_merge_attestation_sha: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    council_verdict_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    shipped_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # Payout clock. A trigger refuses any change to it and to the other columns
    # that decide who is paid and how much.
    taper_started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    disclosure_channel: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_repo: Mapped[str | None] = mapped_column(Text, nullable=True)
    generator_semver: Mapped[str | None] = mapped_column(Text, nullable=True)
    impact_record_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_impact_records.impact_record_id",
            name="popi_receipts_impact_record_fkey",
            use_alter=True,
        ),
        nullable=True,
    )
    impact_override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set together, and only on ``merged_contribution`` receipts.
    contribution_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    contribution_task_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True), nullable=True
    )
    contributor_github_user_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True
    )
    minted_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "track IN ('agent', 'generator', 'mac_runner_security', "
            "'merged_contribution')",
            name="popi_receipts_track_check",
        ),
        ForeignKeyConstraint(
            ["contribution_id", "contribution_task_id", "contributor_github_user_id"],
            [
                "popi_contributions.contribution_id",
                "popi_contributions.task_id",
                "popi_contributions.github_user_id",
            ],
            name="popi_receipts_contribution_fkey",
            use_alter=True,
        ),
        CheckConstraint(
            "num_nonnulls(contribution_id, contribution_task_id, "
            "contributor_github_user_id) = "
            "CASE WHEN track = 'merged_contribution' THEN 3 ELSE 0 END",
            name="popi_receipts_contribution_check",
        ),
        CheckConstraint(
            "track <> 'merged_contribution' "
            "OR private_merge_attestation_sha IS NOT NULL",
            name="popi_receipts_contribution_proof_check",
        ),
        CheckConstraint(
            "length(miner_coldkey) BETWEEN 1 AND 128",
            name="popi_receipts_coldkey_check",
        ),
        CheckConstraint(
            "length(miner_hotkey) BETWEEN 1 AND 128",
            name="popi_receipts_hotkey_check",
        ),
        CheckConstraint(
            "length(submission_id) BETWEEN 1 AND 128",
            name="popi_receipts_submission_check",
        ),
        CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'", name="popi_receipts_source_sha_check"
        ),
        CheckConstraint(
            "feature_slug ~ '^[a-z0-9][a-z0-9_-]{1,95}$'",
            name="popi_receipts_slug_check",
        ),
        CheckConstraint(
            "length(feature_title) BETWEEN 1 AND 200",
            name="popi_receipts_title_check",
        ),
        CheckConstraint(
            "length(feature_summary) BETWEEN 1 AND 2000",
            name="popi_receipts_summary_check",
        ),
        CheckConstraint(
            "impact_tier IN ('T1', 'T2', 'T3')", name="popi_receipts_tier_check"
        ),
        CheckConstraint(
            "length(blog_post_url) BETWEEN 1 AND 512", name="popi_receipts_url_check"
        ),
        CheckConstraint(
            "private_merge_attestation_sha ~ '^[0-9a-f]{64}$'",
            name="popi_receipts_attestation_sha_check",
        ),
        CheckConstraint("version >= 1", name="popi_receipts_version_check"),
        CheckConstraint(
            "revocation_reason IS NULL OR length(revocation_reason) >= 8",
            name="popi_receipts_revocation_reason_check",
        ),
        CheckConstraint(
            "disclosure_channel IS NULL OR disclosure_channel IN "
            "('public', 'private_advisory_or_encrypted_submission')",
            name="popi_receipts_disclosure_channel_check",
        ),
        CheckConstraint(
            "target_repo IS NULL OR length(target_repo) BETWEEN 1 AND 200",
            name="popi_receipts_target_repo_check",
        ),
        CheckConstraint(
            "generator_semver IS NULL OR "
            "generator_semver ~ '^[0-9]+\\.[0-9]+\\.[0-9]+$'",
            name="popi_receipts_generator_semver_check",
        ),
        CheckConstraint(
            "impact_override_reason IS NULL OR length(impact_override_reason) >= 8",
            name="popi_receipts_impact_override_reason_check",
        ),
        CheckConstraint(
            "length(minted_by) BETWEEN 1 AND 320", name="popi_receipts_minted_by_check"
        ),
        UniqueConstraint(
            "track",
            "submission_id",
            "feature_slug",
            name="popi_receipts_submission_feature_uq",
        ),
        Index("popi_receipts_track_shipped_idx", "track", "shipped_at"),
        Index("popi_receipts_coldkey_shipped_idx", "miner_coldkey", "shipped_at"),
        Index("popi_receipts_hotkey_idx", "miner_hotkey"),
        Index(
            "popi_receipts_active_contribution_task_uq",
            "contribution_task_id",
            unique=True,
            postgresql_where=text(
                "contribution_task_id IS NOT NULL AND revoked_at IS NULL"
            ),
        ),
    )


class PopiContributionTask(Base):
    """One contribution task Ditto published in advance. Closing it is one-way."""

    __tablename__ = "popi_contribution_tasks"

    task_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    repo: Mapped[str] = mapped_column(Text, nullable=False)
    issue_number: Mapped[int] = mapped_column(Integer, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_evidence: Mapped[str] = mapped_column(Text, nullable=False)
    max_tier: Mapped[str] = mapped_column(Text, nullable=False)
    task_digest: Mapped[str] = mapped_column(Text, nullable=False)
    published_by: Mapped[str] = mapped_column(Text, nullable=False)
    publish_reason: Mapped[str] = mapped_column(Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    closed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    close_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "repo = lower(repo) AND length(repo) BETWEEN 3 AND 200",
            name="popi_contribution_tasks_repo_check",
        ),
        CheckConstraint("issue_number > 0", name="popi_contribution_tasks_issue_check"),
        CheckConstraint(
            "slug ~ '^[a-z0-9][a-z0-9_-]{1,95}$'",
            name="popi_contribution_tasks_slug_check",
        ),
        CheckConstraint(
            "length(title) BETWEEN 1 AND 200 AND length(scope) BETWEEN 1 AND 4000 "
            "AND length(acceptance_evidence) BETWEEN 1 AND 4000",
            name="popi_contribution_tasks_terms_check",
        ),
        CheckConstraint(
            "max_tier IN ('T1', 'T2', 'T3')",
            name="popi_contribution_tasks_tier_check",
        ),
        CheckConstraint(
            "task_digest ~ '^[0-9a-f]{64}$'",
            name="popi_contribution_tasks_digest_check",
        ),
        CheckConstraint(
            "num_nonnulls(closed_at, closed_by, close_reason) IN (0, 3)",
            name="popi_contribution_tasks_closed_check",
        ),
        UniqueConstraint("slug", name="popi_contribution_tasks_slug_uq"),
        Index(
            "popi_contribution_tasks_open_issue_uq",
            "repo",
            "issue_number",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
    )


class PopiContribution(Base):
    """One pull request offered for one published task. Append-only."""

    __tablename__ = "popi_contributions"

    contribution_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    task_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_contribution_tasks.task_id", name="popi_contributions_task_fkey"
        ),
        nullable=False,
    )
    repo: Mapped[str] = mapped_column(Text, nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    github_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    github_login: Mapped[str] = mapped_column(Text, nullable=False)
    pr_created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    registered_by: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "repo = lower(repo) AND pr_number > 0 AND github_user_id > 0",
            name="popi_contributions_pr_check",
        ),
        UniqueConstraint("repo", "pr_number", name="popi_contributions_pr_uq"),
        UniqueConstraint(
            "contribution_id",
            "task_id",
            "github_user_id",
            name="popi_contributions_identity_uq",
        ),
        Index("popi_contributions_task_idx", "task_id"),
    )


class PopiContributionCheck(Base):
    """What GitHub, the identity link and the agreement said at one time."""

    __tablename__ = "popi_contribution_checks"

    check_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    contribution_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_contributions.contribution_id",
            name="popi_contribution_checks_contribution_fkey",
        ),
        nullable=False,
    )
    checked_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    merged_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    merge_commit_sha: Mapped[str | None] = mapped_column(Text, nullable=True)
    merged_head_sha: Mapped[str | None] = mapped_column(Text, nullable=True)
    ditto_approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reverted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    hotkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    coldkey: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_link_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "miner_github_links.link_id", name="popi_contribution_checks_link_fkey"
        ),
        nullable=True,
    )
    cla_signature_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "cla_signatures.signature_id", name="popi_contribution_checks_cla_fkey"
        ),
        nullable=True,
    )
    blockers: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False)
    evidence_sha256: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(merged_at, merge_commit_sha, merged_head_sha) IN (0, 3)",
            name="popi_contribution_checks_merge_check",
        ),
        CheckConstraint(
            "num_nonnulls(hotkey, coldkey, github_link_id) IN (0, 3)",
            name="popi_contribution_checks_payee_check",
        ),
        CheckConstraint(
            "jsonb_typeof(blockers) = 'array' AND jsonb_typeof(flags) = 'array' "
            "AND jsonb_typeof(evidence) = 'object'",
            name="popi_contribution_checks_json_check",
        ),
        CheckConstraint(
            "evidence_sha256 ~ '^[0-9a-f]{64}$'",
            name="popi_contribution_checks_digest_check",
        ),
        UniqueConstraint(
            "check_id",
            "contribution_id",
            name="popi_contribution_checks_identity_uq",
        ),
        Index("popi_contribution_checks_latest_idx", "contribution_id", "checked_at"),
    )


class PopiContributionDecision(Base):
    """A tier proposal, approval or rejection bound to one check. Append-only."""

    __tablename__ = "popi_contribution_decisions"

    decision_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    contribution_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    check_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    actor_github_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    council_votes: Mapped[list | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('propose_tier', 'approve', 'reject') "
            "AND (kind = 'reject') = (tier IS NULL)",
            name="popi_contribution_decisions_kind_check",
        ),
        CheckConstraint(
            "tier IS NULL OR tier IN ('T1', 'T2', 'T3')",
            name="popi_contribution_decisions_tier_check",
        ),
        CheckConstraint(
            "source IN ('operator', 'council') AND (kind = 'propose_tier' "
            "OR (source = 'operator' AND actor_github_user_id IS NOT NULL))",
            name="popi_contribution_decisions_source_check",
        ),
        # A council proposal carries the votes it came from; nothing else may.
        CheckConstraint(
            "(source = 'council') = (council_votes IS NOT NULL) "
            "AND (council_votes IS NULL OR (jsonb_typeof(council_votes) = 'array' "
            "AND jsonb_array_length(council_votes) >= 2))",
            name="popi_contribution_decisions_votes_check",
        ),
        CheckConstraint(
            "length(reason) >= 8",
            name="popi_contribution_decisions_reason_check",
        ),
        ForeignKeyConstraint(
            ["check_id", "contribution_id"],
            [
                "popi_contribution_checks.check_id",
                "popi_contribution_checks.contribution_id",
            ],
            name="popi_contribution_decisions_check_fkey",
        ),
        Index(
            "popi_contribution_decisions_contribution_idx",
            "contribution_id",
            "created_at",
        ),
    )


class PopiReceiptAudit(Base):
    """Append-only log of every mint, update and revocation of a receipt."""

    __tablename__ = "popi_receipt_audit"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    receipt_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey("popi_receipts.receipt_id", name="popi_receipt_audit_receipt_fkey"),
        nullable=False,
    )
    receipt_version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    changes: Mapped[list] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(Text, nullable=False)
    operator_role: Mapped[str] = mapped_column(Text, nullable=False)
    operator_proof: Mapped[str | None] = mapped_column(Text, nullable=True)
    backfilled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('mint', 'update', 'revoke')",
            name="popi_receipt_audit_action_check",
        ),
        CheckConstraint(
            "jsonb_typeof(changes) = 'array'", name="popi_receipt_audit_changes_check"
        ),
        CheckConstraint("length(reason) >= 8", name="popi_receipt_audit_reason_check"),
        CheckConstraint(
            "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')",
            name="popi_receipt_audit_operator_proof_check",
        ),
        Index("popi_receipt_audit_receipt_idx", "receipt_id", "id"),
    )


class PopiEvaluation(Base):
    """Stage-1 Researchability Gate record, council votes, and structured rejection."""

    __tablename__ = "popi_evaluations"

    evaluation_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    track: Mapped[str] = mapped_column(Text, nullable=False)
    submission_id: Mapped[str] = mapped_column(Text, nullable=False)
    miner_coldkey: Mapped[str] = mapped_column(Text, nullable=False)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    stage1_gate_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    stage1_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    council_status: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_tier: Mapped[str | None] = mapped_column(Text, nullable=True)
    council_votes_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list
    )
    rejection_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    public_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    cited_blog_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    cited_submission_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    gate_slice_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    disclosure_channel: Mapped[str | None] = mapped_column(Text, nullable=True)
    reproducible_poc_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    target_repo: Mapped[str | None] = mapped_column(Text, nullable=True)
    fix_merged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    superseded_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    superseded_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    council_prompt_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    council_completion_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    council_reasoning_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    council_cost_microusd: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    council_billing_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    council_metered_votes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    council_unmetered_votes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    __table_args__ = (
        CheckConstraint(
            "superseded_by IS NULL OR length(superseded_by) BETWEEN 1 AND 320",
            name="popi_evaluations_superseded_by_check",
        ),
        CheckConstraint(
            "superseded_reason IS NULL OR length(superseded_reason) >= 8",
            name="popi_evaluations_superseded_reason_check",
        ),
        CheckConstraint(
            "council_prompt_tokens >= 0 AND council_completion_tokens >= 0 "
            "AND council_reasoning_tokens >= 0 AND council_cost_microusd >= 0 "
            "AND council_metered_votes >= 0 AND council_unmetered_votes >= 0",
            name="popi_evaluations_council_tokens_nonneg_check",
        ),
        CheckConstraint(
            "council_billing_mode IS NULL OR council_billing_mode IN "
            "('hosted_openrouter', 'direct_provider_key', 'manual_local', 'mixed')",
            name="popi_evaluations_council_billing_mode_check",
        ),
        Index("popi_evaluations_track_eval_idx", "track", "evaluated_at"),
        Index("popi_evaluations_submission_idx", "submission_id"),
        Index("popi_evaluations_status_idx", "council_status", "evaluated_at"),
        Index("popi_evaluations_gate_slice_idx", "gate_slice_eligible", "evaluated_at"),
        Index("popi_evaluations_evaluated_at_idx", "evaluated_at"),
    )


class PopiRewardDecision(Base):
    """Append-only log of declined rewards and undone declines."""

    __tablename__ = "popi_reward_decisions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    evaluation_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_evaluations.evaluation_id",
            name="popi_reward_decisions_evaluation_fkey",
        ),
        nullable=False,
    )
    track: Mapped[str] = mapped_column(Text, nullable=False)
    submission_id: Mapped[str] = mapped_column(Text, nullable=False)
    # ``NULL`` covers the whole submission.
    feature_slug: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    public_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operator: Mapped[str] = mapped_column(Text, nullable=False)
    operator_proof: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "(action = 'decline' AND public_reason IS NOT NULL) "
            "OR (action = 'undo' AND public_reason IS NULL)",
            name="popi_reward_decisions_action_check",
        ),
        CheckConstraint(
            "length(reason) >= 8", name="popi_reward_decisions_reason_check"
        ),
        CheckConstraint(
            "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')",
            name="popi_reward_decisions_operator_proof_check",
        ),
        Index("popi_reward_decisions_submission_idx", "submission_id", "id"),
    )


class Sn118InfraCostSettings(Base):
    """Singleton CAS-guarded operator fixed infrastructure cost schedule."""

    __tablename__ = "sn118_infra_cost_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    configured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    items_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="sn118_infra_cost_settings_singleton_check"),
        CheckConstraint(
            "revision >= 0", name="sn118_infra_cost_settings_revision_check"
        ),
        CheckConstraint(
            "jsonb_typeof(items_json) = 'array'",
            name="sn118_infra_cost_settings_items_array_check",
        ),
    )


class Sn118InfraCostRevision(Base):
    """Append-only audit history for ``sn118_infra_cost_settings`` mutations."""

    __tablename__ = "sn118_infra_cost_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    configured: Mapped[bool] = mapped_column(Boolean, nullable=False)
    items_json: Mapped[list] = mapped_column(JSONB, nullable=False)
    monthly_total_usd_micros: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "revision >= 1 AND parent_revision >= 0 AND parent_revision = revision - 1",
            name="sn118_infra_cost_revisions_chain_check",
        ),
        CheckConstraint(
            "monthly_total_usd_micros >= 0",
            name="sn118_infra_cost_revisions_monthly_nonneg_check",
        ),
        CheckConstraint(
            "jsonb_typeof(items_json) = 'array'",
            name="sn118_infra_cost_revisions_items_array_check",
        ),
        CheckConstraint(
            "length(reason) >= 8",
            name="sn118_infra_cost_revisions_reason_check",
        ),
        CheckConstraint(
            "length(actor) BETWEEN 1 AND 320",
            name="sn118_infra_cost_revisions_actor_check",
        ),
        Index("sn118_infra_cost_revisions_created_idx", "created_at"),
    )


class PopiImpactRecord(Base):
    """Append-only on/off measurement of one agent PoPI feature."""

    __tablename__ = "popi_impact_records"

    impact_record_id: Mapped[UUID] = mapped_column(
        SaUUID(as_uuid=True), primary_key=True
    )
    submission_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    feature_slug: Mapped[str] = mapped_column(Text, nullable=False)
    evaluation_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_evaluations.evaluation_id",
            name="popi_impact_records_evaluation_fkey",
        ),
        nullable=True,
    )
    receipt_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey("popi_receipts.receipt_id", name="popi_impact_records_receipt_fkey"),
        nullable=True,
    )
    metric: Mapped[str] = mapped_column(Text, nullable=False)
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False)
    off_value: Mapped[float] = mapped_column(Float, nullable=False)
    on_value: Mapped[float] = mapped_column(Float, nullable=False)
    interval_low: Mapped[float] = mapped_column(Float, nullable=False)
    interval_high: Mapped[float] = mapped_column(Float, nullable=False)
    confidence_level: Mapped[float] = mapped_column(Float, nullable=False)
    blind_on_preferred: Mapped[int | None] = mapped_column(Integer, nullable=True)
    blind_off_preferred: Mapped[int | None] = mapped_column(Integer, nullable=True)
    blind_ties: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eval_set_commitment: Mapped[str] = mapped_column(Text, nullable=False)
    code_revision: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    blind_result: Mapped[str] = mapped_column(Text, nullable=False)
    thresholds_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    settings_version: Mapped[int] = mapped_column(Integer, nullable=False)
    supersedes_id: Mapped[UUID | None] = mapped_column(
        SaUUID(as_uuid=True),
        ForeignKey(
            "popi_impact_records.impact_record_id",
            name="popi_impact_records_supersedes_fkey",
        ),
        nullable=True,
    )
    correction_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("supersedes_id", name="popi_impact_records_supersedes_uq"),
        CheckConstraint(
            "num_nonnulls(evaluation_id, receipt_id) = 1",
            name="popi_impact_records_subject_check",
        ),
        CheckConstraint(
            "outcome IN ('gain', 'neutral', 'harm', 'not_measured')",
            name="popi_impact_records_outcome_check",
        ),
        CheckConstraint(
            "blind_result IN ('preferred', 'no_clear_preference', 'not_run')",
            name="popi_impact_records_blind_result_check",
        ),
        CheckConstraint(
            "num_nonnulls(blind_on_preferred, blind_off_preferred, blind_ties) "
            "IN (0, 3)",
            name="popi_impact_records_blind_counts_check",
        ),
        CheckConstraint("sample_size >= 1", name="popi_impact_records_sample_check"),
        CheckConstraint(
            "interval_low <= interval_high", name="popi_impact_records_interval_check"
        ),
        CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'",
            name="popi_impact_records_source_sha_check",
        ),
        CheckConstraint(
            "eval_set_commitment ~ '^[0-9a-f]{64}$'",
            name="popi_impact_records_commitment_check",
        ),
        CheckConstraint(
            "(supersedes_id IS NULL AND correction_reason IS NULL) OR "
            "(supersedes_id IS NOT NULL AND length(correction_reason) >= 8)",
            name="popi_impact_records_correction_check",
        ),
        Index(
            "popi_impact_records_root_uq",
            "submission_id",
            "feature_slug",
            unique=True,
            postgresql_where=text("supersedes_id IS NULL"),
        ),
        Index(
            "popi_impact_records_feature_idx",
            "submission_id",
            "feature_slug",
            "created_at",
        ),
    )


class MacComputeImSettings(Base):
    """Singleton policy for SN118 Shadow-Mode Mac Compute Sub-IM (default: shadow)."""

    __tablename__ = "mac_compute_im_settings"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    mode: Mapped[str] = mapped_column(Text, nullable=False, default="shadow")
    shadow_emission_share_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000
    )
    expected_team_id: Mapped[str] = mapped_column(
        Text, nullable=False, default="HS4W876DT9"
    )
    allowed_binary_sha256s: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: [
            "65638d4cf2e83ce0b9ee678606142fd2a34fe2f455fa5ea4f5580f782cae3198",
            "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201",
        ],
    )
    require_strict_mdm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    min_tier: Mapped[str] = mapped_column(Text, nullable=False, default="tier2")
    scoring_params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MacComputeImSettingsRevision(Base):
    """Append-only audit trail for ``mac_compute_im_settings`` mutations."""

    __tablename__ = "mac_compute_im_settings_revisions"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    settings_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("mac_compute_im_settings_revisions_created_idx", "created_at"),
    )


class MacComputeChallenge(Base):
    """Single-use replay-protected 32-byte hex challenge for Mac Compute attestation."""

    __tablename__ = "mac_compute_challenges"

    challenge: Mapped[str] = mapped_column(Text, primary_key=True)
    miner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )

    __table_args__ = (
        Index(
            "mac_compute_challenges_hotkey_expires_idx",
            "miner_hotkey",
            "expires_at",
        ),
    )


class MacComputeNode(Base):
    """Registered Apple Silicon Mac Compute node attested via mac-runner."""

    __tablename__ = "mac_compute_nodes"

    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    node_fingerprint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    owner_hotkey: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(
        Text, nullable=False, default="standalone_miner"
    )
    public_key_pem: Mapped[str] = mapped_column(Text, nullable=False)
    public_key_base64: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_backing: Mapped[str] = mapped_column(Text, nullable=False)
    chip_model: Mapped[str] = mapped_column(Text, nullable=False)
    hardware_model: Mapped[str] = mapped_column(Text, nullable=False)
    unified_memory_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    total_physical_cores: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    metal_gflops: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_vm_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_vm_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    security_tier: Mapped[str] = mapped_column(Text, nullable=False, default="tier1")
    tier2_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tier2_strict_mdm_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    runner_binary_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    team_identifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    blocking_reasons: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    job_isolation: Mapped[str] = mapped_column(
        Text, nullable=False, default="unattested", server_default="unattested"
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="active")
    last_attestation_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_heartbeat_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    # Seconds observed online, keyed by the hour (Unix time // 3600) they fell in.
    uptime_hours: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Unscheduled restarts, keyed like ``uptime_hours``.
    restart_hours: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    uptime_seconds_24h: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    uptime_seconds_7d: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consecutive_uptime_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    unscheduled_restarts_7d: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    network_latency_ewma_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    network_latency_p95_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    network_jitter_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    network_upload_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    network_download_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_network_probe_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    lease_completed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    lease_failed_start_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    lease_node_lost_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    lease_graceful_drain_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    last_node_lost_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    verified_probe_passes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    score_breakdown_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    shadow_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    shadow_weight_bps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("mac_compute_nodes_owner_hotkey_idx", "owner_hotkey"),
        Index("mac_compute_nodes_status_tier2_idx", "status", "tier2_eligible"),
        Index("mac_compute_nodes_shadow_score_idx", "shadow_score"),
    )


class MacComputeProbeReceipt(Base):
    """Synthetic liveness/attestation/benchmark/network probe receipt in shadow mode."""

    __tablename__ = "mac_compute_probe_receipts"

    receipt_id: Mapped[UUID] = mapped_column(SaUUID(as_uuid=True), primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    probe_type: Mapped[str] = mapped_column(Text, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    challenge: Mapped[str | None] = mapped_column(Text, nullable=True)
    metal_gflops: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    jitter_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    upload_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    download_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    details_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["node_id"],
            ["mac_compute_nodes.node_id"],
            name="mac_compute_probe_receipts_node_fk",
            ondelete="CASCADE",
        ),
        Index(
            "mac_compute_probe_receipts_node_recorded_idx",
            "node_id",
            "recorded_at",
        ),
    )


class MacComputeLeaseOutcome(Base):
    """Idempotent lease execution outcome reported by Ditto's Compute Router."""

    __tablename__ = "mac_compute_lease_outcomes"

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, nullable=False)
    lease_id: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    details_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    recorded_by: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["node_id"],
            ["mac_compute_nodes.node_id"],
            name="mac_compute_lease_outcomes_node_fk",
            ondelete="CASCADE",
        ),
        Index(
            "mac_compute_lease_outcomes_node_occurred_idx",
            "node_id",
            "occurred_at",
        ),
        Index(
            "mac_compute_lease_outcomes_node_outcome_idx",
            "node_id",
            "outcome",
            "occurred_at",
        ),
    )
