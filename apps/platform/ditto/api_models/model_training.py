"""Wire models for SN118 ``model_training`` (Data + Methodology + Weights) lane.

Miners submit inert declarative multi-stage training recipes plus curated JSONL
datasets (``dmt1:<manifest_sha256>``), optionally paired with a LoRA checkpoint
for pre-check. Ditto's trusted GPU trainer replays the recipe on top of the
season's rolling King ``M`` (or allowlisted base), merges
``round_bf16(fp32_king + lora)``, enforces KL drift, recitation, and paired
statistical improvement gates, and publishes crowned winners' datasets and
recipes while keeping non-crowned research private.

Build contract: ``docs/research/cpm/model-training-competition-v1.md``.

Settings ``mode`` defaults to ``off`` (empty or corrupt revision resolves to
``off``: no uploads, no seasons, no leases, an empty ledger). The track is
``KNOWN`` but not ``PAYABLE``, so validators fold it in ``SHADOW`` at 0 bps.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ditto.api_models.model_context import QWEN35_LORA_TARGETS

MODEL_TRAINING_COMPETITION = "model_training"
MODEL_TRAINING_SETTINGS_SCOPE = "*"
TRAINING_SCORE_VERSION = 1
MANIFEST_SCHEMA = "ditto-model-training-manifest-v1"
MANIFEST_FILENAME = "training-manifest.json"
RECIPE_SCHEMA = "ditto-training-recipe-v1"
RECIPE_FILENAME = "recipe.json"
SIGNATURE_DOMAIN = "ditto-model-training-v1"
COMMITMENT_PREFIX = "dmt1:"
SEASON_SEED_DOMAIN = "dmt-season"
SEASON_COMMIT_DOMAIN = "dmt-season-commit"
SEEDS_PER_SEASON = 3
MIB = 1 << 20
GIB = 1 << 30
MAX_MANIFEST_BYTES = 128 << 10
MAX_MANIFEST_FILES = 64
MAX_RECIPE_BYTES = 64 << 10
MAX_ATTESTATION_CHARS = 4_000
MAX_METHODOLOGY_NOTES_CHARS = 8_000
MAX_REJECT_REASON_CHARS = 1_000
MAX_FAULT_DETAIL_CHARS = 2_000
ALLOWED_LICENSES = ("apache-2.0", "mit")
# Cap per-submission Ditto Credits admission fee at $100 (well below JS 2^53).
MAX_ADMISSION_FEE_MICROUSD = 100_000_000

ModelTrainingMode = Literal["off", "shadow", "enforce"]
TargetRole = Literal["executor", "cpm", "docpointer", "tools_head"]
TrainingSubmissionKind = Literal["recipe_data", "recipe_data_weights"]
TrainingStageMethod = Literal["sft", "dpo", "grpo"]
LrSchedule = Literal["cosine", "linear", "constant"]
LossWeighting = Literal["assistant_only", "full"]
AdmissionFeeMode = Literal["off", "ditto_credits"]
SubmissionStatus = Literal["screening", "queued", "scored", "rejected", "superseded"]
ReleaseStatus = Literal["private", "embargoed", "released"]
RunKind = Literal["submission", "reference"]
RunStatus = Literal["queued", "leased", "scored", "failed", "abandoned"]
CreditChargeStatus = Literal[
    "pending", "charged", "refund_pending", "refunded", "failed", "uncertain"
]
FaultKind = Literal[
    "infra",
    "nondeterministic",
    "training_failed",
    "invalid_recipe",
    "invalid_dataset",
    "kl_out_of_bounds",
    "recitation_exceeded",
]
MAX_FAULT_REQUEST_DETAIL_CHARS = MAX_FAULT_DETAIL_CHARS - max(
    len(f"{kind}: ") for kind in get_args(FaultKind)
)

_SHA256 = r"^[0-9a-f]{64}$"
_REVISION = r"^[0-9a-f]{40}$"
_SS58 = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"
_BASE_ID = r"^[a-z0-9][a-z0-9._-]{0,63}$"
_STAGE_NAME = r"^[a-z0-9][a-z0-9._-]{0,63}$"
HF_REPO_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$"

ROTATE_SEASON_CONFIRMATION = "ROTATE MODEL TRAINING SEASON"
RESCORE_SUBMISSION_CONFIRMATION = "RESCORE MODEL TRAINING SUBMISSION"
REJECT_SUBMISSION_CONFIRMATION = "REJECT MODEL TRAINING SUBMISSION"
OperatorAction = Literal["rotate_season", "rescore", "reject"]


def signature_payload(
    *,
    hotkey: str,
    hf_repo: str,
    revision: str,
    manifest_sha256: str,
    ts: int,
    nonce: UUID | str,
) -> bytes:
    """Exact bytes a miner signs (contract section 2.4)."""
    return (
        f"{SIGNATURE_DOMAIN}:{hotkey}:{hf_repo}:{revision}:"
        f"{manifest_sha256}:{ts}:{nonce}"
    ).encode("ascii")


def commitment_value(manifest_sha256: str) -> str:
    """On-chain ``Commitments`` text for a submission (contract section 2.4)."""
    return f"{COMMITMENT_PREFIX}{manifest_sha256}"


def season_commitment(season: int, secret_hex: str) -> str:
    """Commit hash for a season's server secret."""
    return hashlib.sha256(
        f"{SEASON_COMMIT_DOMAIN}:{season}:{secret_hex}".encode("ascii")
    ).hexdigest()


def season_seeds(season: int, open_block_hash: str) -> list[int]:
    """Deterministic uint64 public eval seeds for a season (contract section 4.1)."""
    return [
        int.from_bytes(
            hashlib.sha256(
                f"{SEASON_SEED_DOMAIN}:{season}:{k}:{open_block_hash}".encode("ascii")
            ).digest()[:8],
            "big",
        )
        for k in range(SEEDS_PER_SEASON)
    ]


def generate_seed(seed: int) -> int:
    """Convert uint64 season seed to signed int64 for Go ``cmd/generate -seed``."""
    if not 0 <= seed < 1 << 64:
        raise ValueError(f"season seed {seed} is not a uint64")
    return seed - (1 << 64) if seed >= 1 << 63 else seed


def training_composite_score(public_score: float, holdout_score: float) -> float:
    """Weighted composite score across public DittoBench and private holdout."""
    return 0.50 * public_score + 0.50 * holdout_score


def is_crown_eligible(
    *,
    score: float,
    king_score: float | None,
    paired_z: float | None,
    kl_tok: float | None,
    recitation_share: float | None,
    crown_margin: float,
    min_crown_z: float,
    min_kl_tok: float,
    max_kl_tok: float,
    max_recitation_share: float,
) -> bool:
    """Paired crown-gate predicate (contract section 4.2)."""
    if (
        king_score is None
        or paired_z is None
        or kl_tok is None
        or recitation_share is None
    ):
        return False
    if not all(
        math.isfinite(v)
        for v in (score, king_score, paired_z, kl_tok, recitation_share)
    ):
        return False
    if not (min_kl_tok <= kl_tok <= max_kl_tok):
        return False
    if recitation_share > max_recitation_share:
        return False
    if score < king_score + crown_margin:
        return False
    return paired_z >= min_crown_z


def model_training_settings_confirmation(mode: str) -> str:
    """Exact confirmation phrase a settings write must carry."""
    return f"APPLY MODEL TRAINING COMPETITION {mode.upper()}"


class ModelTrainingModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


# --- allowlisted bases & settings -------------------------------------------


class ModelTrainingBase(BaseModel):
    """One allowlisted base model and role (contract section 2.1)."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    base_id: Annotated[str, Field(pattern=_BASE_ID)]
    target_role: TargetRole
    hf_repo: Annotated[str, Field(pattern=HF_REPO_PATTERN)]
    revision: Annotated[str, Field(pattern=_REVISION)]
    parameters: Annotated[int, Field(ge=1)]
    architectures: Annotated[list[str], Field(min_length=1, max_length=4)]
    lora_target_modules: Annotated[list[str], Field(min_length=1, max_length=32)]


DEFAULT_BASES = (
    ModelTrainingBase(
        base_id="qwen3.5-2b",
        target_role="executor",
        hf_repo="Qwen/Qwen3.5-2B",
        revision="15852e8c163646a192a3572f9f7b7a05a170e1c9",
        parameters=2_270_000_000,
        architectures=["Qwen3_5ForConditionalGeneration"],
        lora_target_modules=list(QWEN35_LORA_TARGETS),
    ),
    ModelTrainingBase(
        base_id="qwen3.5-0.8b",
        target_role="cpm",
        hf_repo="Qwen/Qwen3.5-0.8B",
        revision="2fc06364715b967f1860aea9cf38778875588b17",
        parameters=870_000_000,
        architectures=["Qwen3_5ForConditionalGeneration"],
        lora_target_modules=list(QWEN35_LORA_TARGETS),
    ),
)

DEFAULT_RANK_SHARES = (0.50, 0.20, 0.13, 0.10, 0.07)


def _finite_unit(value: float) -> float:
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError("value must be finite and between 0 and 1")
    return value


class ModelTrainingSettings(BaseModel):
    """Complete ``model_training`` competition policy stored per revision."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    mode: ModelTrainingMode = "off"
    base_allowlist: Annotated[
        list[ModelTrainingBase], Field(min_length=1, max_length=8)
    ] = Field(default_factory=lambda: list(DEFAULT_BASES))
    max_lora_rank: Annotated[int, Field(ge=4, le=256)] = 64
    max_total_steps: Annotated[int, Field(ge=10, le=20_000)] = 2_000
    max_stages: Annotated[int, Field(ge=1, le=8)] = 5
    max_seq_len: Annotated[int, Field(ge=512, le=131_072)] = 16_384
    max_dataset_bytes: Annotated[int, Field(ge=1 * MIB, le=4 * GIB)] = 512 * MIB
    max_examples: Annotated[int, Field(ge=10, le=500_000)] = 50_000
    max_total_bytes: Annotated[int, Field(ge=1 * MIB, le=16 * GIB)] = 6 * GIB
    max_dataset_overlap: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.85
    upload_cooldown_seconds: Annotated[int, Field(ge=60, le=7 * 86_400)] = 21_600
    require_ditto_account_link: bool = True
    admission_fee_mode: AdmissionFeeMode = "off"
    admission_fee_microusd: Annotated[
        int, Field(ge=0, le=MAX_ADMISSION_FEE_MICROUSD)
    ] = 2_000_000
    season_days: Annotated[int, Field(ge=1, le=60)] = 7
    crown_margin: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.015
    min_crown_z: Annotated[float, Field(ge=0.0, le=10.0, allow_inf_nan=False)] = 1.96
    min_kl_tok: Annotated[float, Field(ge=0.0, le=10.0, allow_inf_nan=False)] = 0.0014
    max_kl_tok: Annotated[float, Field(ge=0.001, le=20.0, allow_inf_nan=False)] = 0.25
    max_recitation_share: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.05
    embargo_hours: Annotated[int, Field(ge=0, le=8_760)] = 24
    rank_shares: Annotated[list[float], Field(min_length=1, max_length=16)] = Field(
        default_factory=lambda: list(DEFAULT_RANK_SHARES)
    )
    bench_version: Annotated[int, Field(ge=1, le=999)] = 19
    lease_ttl_seconds: Annotated[int, Field(ge=600, le=86_400)] = 14_400
    max_attempts: Annotated[int, Field(ge=1, le=20)] = 3

    @model_validator(mode="after")
    def _coherent(self) -> ModelTrainingSettings:
        seen_ids: set[str] = set()
        for base in self.base_allowlist:
            if base.base_id in seen_ids:
                raise ValueError(f"duplicate base_id {base.base_id!r}")
            seen_ids.add(base.base_id)
        if self.min_kl_tok > self.max_kl_tok:
            raise ValueError("min_kl_tok must be <= max_kl_tok")
        if (
            self.admission_fee_mode == "ditto_credits"
            and not self.require_ditto_account_link
        ):
            raise ValueError(
                "admission_fee_mode='ditto_credits' requires "
                "require_ditto_account_link=True"
            )
        if (
            self.admission_fee_mode == "ditto_credits"
            and self.admission_fee_microusd <= 0
        ):
            raise ValueError(
                "admission_fee_microusd must be positive when "
                "admission_fee_mode='ditto_credits'"
            )
        total = 0.0
        prev = 1.0
        for share in self.rank_shares:
            _finite_unit(share)
            if share > prev + 1e-12:
                raise ValueError("rank_shares must not increase with rank")
            prev = share
            total += share
        if total > 1.0 + 1e-9 or total <= 0.0:
            raise ValueError("rank_shares must sum to (0, 1]")
        return self

    def base(self, base_id: str) -> ModelTrainingBase | None:
        for item in self.base_allowlist:
            if item.base_id == base_id:
                return item
        return None


# --- declarative recipe & manifest (contract section 2.3 & 2.4) -------------


class TrainingStageSpec(BaseModel):
    """One ordered stage in a declarative multi-stage training recipe."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: Annotated[str, Field(pattern=_STAGE_NAME)]
    method: TrainingStageMethod
    dataset_file: Annotated[str, Field(min_length=1, max_length=256)]
    steps: Annotated[int, Field(ge=1, le=20_000)]
    learning_rate: Annotated[float, Field(ge=1e-7, le=1e-2, allow_inf_nan=False)]
    warmup_ratio: Annotated[float, Field(ge=0.0, le=0.5, allow_inf_nan=False)] = 0.05
    lr_schedule: LrSchedule = "cosine"
    batch_size: Annotated[int, Field(ge=1, le=512)] = 16
    max_seq_len: Annotated[int, Field(ge=256, le=131_072)] = 6_144
    lora_rank: Annotated[int, Field(ge=4, le=256)] = 32
    lora_alpha: Annotated[int, Field(ge=4, le=512)] = 64
    lora_dropout: Annotated[float, Field(ge=0.0, le=0.5, allow_inf_nan=False)] = 0.05
    target_modules: Annotated[list[str], Field(min_length=1, max_length=32)]
    loss_weighting: LossWeighting = "assistant_only"
    kl_coef: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.0
    beta: Annotated[float, Field(ge=0.001, le=2.0, allow_inf_nan=False)] = 0.1
    seed: Annotated[int, Field(ge=0, le=2**31 - 1)] = 42

    @field_validator("dataset_file")
    @classmethod
    def _clean_dataset_path(cls, value: str) -> str:
        if (
            value.startswith("/")
            or "\\" in value
            or ".." in value.split("/")
            or not value.endswith(".jsonl")
        ):
            raise ValueError(
                "dataset_file must be a clean relative .jsonl path without '..'"
            )
        return value

    @field_validator("target_modules")
    @classmethod
    def _unique_modules(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("target_modules must not contain duplicates")
        return value


class TrainingRecipe(BaseModel):
    """Inert declarative training methodology (contract section 2.3)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_id: Annotated[str, Field(alias="schema")] = RECIPE_SCHEMA
    target_role: TargetRole
    base_id: Annotated[str, Field(pattern=_BASE_ID)]
    parent_king_id: Annotated[str, Field(min_length=1, max_length=64)] = "base"
    stages: Annotated[list[TrainingStageSpec], Field(min_length=1, max_length=8)]
    methodology_notes: Annotated[str, Field(max_length=MAX_METHODOLOGY_NOTES_CHARS)] = (
        ""
    )

    @model_validator(mode="after")
    def _validate_recipe(self) -> TrainingRecipe:
        if self.schema_id != RECIPE_SCHEMA:
            raise ValueError(f"recipe schema must be {RECIPE_SCHEMA!r}")
        names = [s.name for s in self.stages]
        if len(set(names)) != len(names):
            raise ValueError("stage names must be unique")
        return self

    def total_steps(self) -> int:
        return sum(s.steps for s in self.stages)


class ManifestFileEntry(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    path: Annotated[str, Field(min_length=1, max_length=256)]
    sha256: Annotated[str, Field(pattern=_SHA256)]
    bytes: Annotated[int, Field(ge=1)]

    @field_validator("path")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        if value.startswith("/") or "\\" in value or ".." in value.split("/"):
            raise ValueError("manifest file path must be relative without '..'")
        return value


class ModelTrainingManifest(BaseModel):
    """Repo-root ``training-manifest.json`` (contract section 2.4)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_id: Annotated[str, Field(alias="schema")] = MANIFEST_SCHEMA
    track: str = MODEL_TRAINING_COMPETITION
    target_role: TargetRole
    base_id: Annotated[str, Field(pattern=_BASE_ID)]
    kind: TrainingSubmissionKind = "recipe_data"
    recipe_file: Annotated[str, Field(min_length=1, max_length=256)] = RECIPE_FILENAME
    files: Annotated[
        list[ManifestFileEntry], Field(min_length=2, max_length=MAX_MANIFEST_FILES)
    ]
    license: str
    data_provenance_attestation: Annotated[
        str, Field(max_length=MAX_ATTESTATION_CHARS)
    ] = ""

    @model_validator(mode="after")
    def _validate_manifest(self) -> ModelTrainingManifest:
        if self.schema_id != MANIFEST_SCHEMA:
            raise ValueError(f"manifest schema must be {MANIFEST_SCHEMA!r}")
        if self.track != MODEL_TRAINING_COMPETITION:
            raise ValueError(f"manifest track must be {MODEL_TRAINING_COMPETITION!r}")
        if self.license.lower() not in ALLOWED_LICENSES:
            raise ValueError(f"license must be one of {ALLOWED_LICENSES}")
        paths = [f.path for f in self.files]
        if len(set(paths)) != len(paths):
            raise ValueError("manifest files must not repeat a path")
        if self.recipe_file not in paths:
            raise ValueError(
                f"manifest files must include recipe_file {self.recipe_file!r}"
            )
        if not any(p.endswith(".jsonl") for p in paths):
            raise ValueError("manifest files must include at least one .jsonl dataset")
        return self

    def total_bytes(self) -> int:
        return sum(f.bytes for f in self.files)

    def dataset_bytes(self) -> int:
        return sum(f.bytes for f in self.files if f.path.endswith(".jsonl"))


# --- public & miner endpoints -----------------------------------------------


class ModelTrainingUploadTerms(ModelTrainingModel):
    mode: ModelTrainingMode
    accepting_submissions: bool
    bases: list[ModelTrainingBase]
    max_lora_rank: int
    max_total_steps: int
    max_stages: int
    max_seq_len: int
    max_dataset_bytes: int
    max_examples: int
    max_total_bytes: int
    max_dataset_overlap: float
    upload_cooldown_seconds: int
    require_ditto_account_link: bool
    admission_fee_mode: AdmissionFeeMode
    admission_fee_microusd: int
    crown_margin: float
    min_crown_z: float
    min_kl_tok: float
    max_kl_tok: float
    max_recitation_share: float
    embargo_hours: int
    season: int | None = None
    king_submission_id: UUID | None = None
    commitment_prefix: str = COMMITMENT_PREFIX
    signature_domain: str = SIGNATURE_DOMAIN
    manifest_schema: str = MANIFEST_SCHEMA
    recipe_schema: str = RECIPE_SCHEMA


class ModelTrainingSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    hotkey: Annotated[str, Field(pattern=_SS58)]
    hf_repo: Annotated[str, Field(pattern=HF_REPO_PATTERN)]
    revision: Annotated[str, Field(pattern=_REVISION)]
    manifest_raw: Annotated[str, Field(min_length=2, max_length=MAX_MANIFEST_BYTES)]

    @field_validator("manifest_raw")
    @classmethod
    def _manifest_raw_byte_bound(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError("manifest_raw exceeds MAX_MANIFEST_BYTES bytes")
        return value

    manifest_sha256: Annotated[str, Field(pattern=_SHA256)]
    ts: Annotated[int, Field(ge=1)]
    nonce: UUID
    signature: Annotated[str, Field(min_length=64, max_length=256)]


class ModelTrainingCreditChargeView(ModelTrainingModel):
    charge_id: UUID
    submission_id: UUID
    hotkey: str
    ditto_user_id: str
    link_source: str
    amount_microusd: int
    status: CreditChargeStatus
    idempotency_key: str
    external_receipt: str | None = None
    error_detail: str | None = None
    created_at: datetime
    updated_at: datetime


class ModelTrainingRunSummary(ModelTrainingModel):
    run_id: UUID
    season: int
    kind: RunKind
    status: RunStatus
    score: float | None = None
    public_score: float | None = None
    holdout_score: float | None = None
    paired_z: float | None = None
    kl_tok: float | None = None
    recitation_share: float | None = None
    eligible: bool = False
    gpu_sku: str | None = None
    attempts: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    fault: str | None = None


class ModelTrainingSubmissionSummary(ModelTrainingModel):
    """Public/miner summary (hides private repo/dataset until crowned & released)."""

    submission_id: UUID
    hotkey: str
    target_role: TargetRole
    base_id: str
    kind: TrainingSubmissionKind
    commitment_block: int
    total_bytes: int
    dataset_bytes: int
    example_count: int | None = None
    stage_count: int | None = None
    total_steps: int | None = None
    status: SubmissionStatus
    reject_reason: str | None = None
    release_status: ReleaseStatus = "private"
    crowned_season: int | None = None
    crowned_at: datetime | None = None
    release_at: datetime | None = None
    released_at: datetime | None = None
    # Public repo/revision are exposed ONLY once released (or on admin/owner views).
    public_hf_repo: str | None = None
    public_revision: str | None = None
    canonical_recipe_sha256: str | None = None
    canonical_dataset_sha256: str | None = None
    canonical_bundle_sha256: str | None = None
    created_at: datetime
    updated_at: datetime
    latest_run: ModelTrainingRunSummary | None = None


class ModelTrainingSubmissionResponse(ModelTrainingModel):
    submission: ModelTrainingSubmissionSummary
    credit_charge: ModelTrainingCreditChargeView | None = None


class ModelTrainingSubmissionListResponse(ModelTrainingModel):
    submissions: list[ModelTrainingSubmissionSummary]
    total: int


class ModelTrainingSeasonView(ModelTrainingModel):
    season: int
    open_block: int
    open_block_hash: str
    secret_commitment: str
    seeds: list[int]
    seed_strings: list[str]
    bench_version: int
    training_score_version: int
    king_submission_id: UUID | None = None
    king_scores: dict[str, float] = Field(default_factory=dict)
    gpu_sku: str | None = None
    settings_revision: int
    opened_at: datetime
    closes_at: datetime
    closed_at: datetime | None = None


class ModelTrainingSeasonListResponse(ModelTrainingModel):
    seasons: list[ModelTrainingSeasonView]


class ModelTrainingBoardEntry(ModelTrainingModel):
    rank: int | None = None
    submission_id: UUID
    hotkey: str
    target_role: TargetRole
    base_id: str
    kind: TrainingSubmissionKind
    commitment_block: int
    score: float
    public_score: float | None = None
    holdout_score: float | None = None
    king_score: float | None = None
    delta_vs_king: float | None = None
    paired_z: float | None = None
    kl_tok: float | None = None
    recitation_share: float | None = None
    eligible: bool
    crowned: bool = False
    release_status: ReleaseStatus = "private"
    public_hf_repo: str | None = None
    public_revision: str | None = None


class ModelTrainingBoardResponse(ModelTrainingModel):
    mode: ModelTrainingMode
    season: ModelTrainingSeasonView | None = None
    entries: list[ModelTrainingBoardEntry] = Field(default_factory=list)
    generated_at: datetime


class ModelTrainingLedgerEntry(ModelTrainingModel):
    hotkey: str
    submission_id: UUID
    score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    eligible: bool = False
    commitment_block: Annotated[int, Field(ge=0)]
    season: Annotated[int, Field(ge=0)]


class ModelTrainingLedgerResponse(ModelTrainingModel):
    entries: list[ModelTrainingLedgerEntry] = Field(default_factory=list)
    count: int = 0
    season: int | None = None
    training_score_version: int = TRAINING_SCORE_VERSION
    mode: str = "off"
    rank_shares: list[float] | None = None
    generated_at: datetime | None = None


class CrownedReleaseEntry(ModelTrainingModel):
    """Publicly released winner dataset + declarative training recipe."""

    submission_id: UUID
    hotkey: str
    crowned_season: int
    target_role: TargetRole
    base_id: str
    hf_repo: str
    revision: str
    canonical_recipe_sha256: str
    canonical_dataset_sha256: str
    canonical_bundle_sha256: str
    example_count: int | None = None
    recipe: dict[str, object]
    methodology_notes: str = ""
    crowned_at: datetime
    released_at: datetime


class CrownedReleaseListResponse(ModelTrainingModel):
    releases: list[CrownedReleaseEntry]
    total: int


# --- trusted GPU trainer / scorer endpoints ---------------------------------


class ModelTrainingWorkSubmission(ModelTrainingModel):
    submission_id: UUID
    hotkey: str
    hf_repo: str
    revision: str
    manifest: dict[str, object]
    manifest_sha256: str
    recipe: dict[str, object] | None = None
    canonical_recipe_sha256: str | None = None
    canonical_dataset_sha256: str | None = None
    target_role: TargetRole
    base_id: str
    kind: TrainingSubmissionKind


class ModelTrainingWorkSettings(ModelTrainingModel):
    bench_version: int
    max_lora_rank: int
    max_total_steps: int
    max_seq_len: int
    crown_margin: float
    min_crown_z: float
    min_kl_tok: float
    max_kl_tok: float
    max_recitation_share: float


class ModelTrainingWorkItem(ModelTrainingModel):
    run_id: UUID
    lease_id: UUID
    lease_expires_at: datetime
    kind: RunKind
    season: int
    training_score_version: int
    seeds: list[int]
    seed_strings: list[str]
    generate_seeds: list[int]
    base: ModelTrainingBase
    king_submission_id: UUID | None = None
    submission: ModelTrainingWorkSubmission | None = None
    settings: ModelTrainingWorkSettings


class ModelTrainingPerSeedScore(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    seed: int
    public_score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    holdout_score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


class ModelTrainingResultRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    run_id: UUID
    lease_id: UUID
    scorer_id: Annotated[str, Field(min_length=1, max_length=120)]
    scorer_version: Annotated[str, Field(min_length=1, max_length=64)]
    gpu_sku: Annotated[str, Field(min_length=1, max_length=64)]
    training_score_version: int = TRAINING_SCORE_VERSION
    public_score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    holdout_score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    paired_z: Annotated[float | None, Field(allow_inf_nan=False)] = None
    kl_tok: Annotated[float | None, Field(ge=0.0, allow_inf_nan=False)] = None
    recitation_share: Annotated[
        float | None, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = None
    merged_weights_sha256: Annotated[str | None, Field(pattern=_SHA256)] = None
    components: dict[str, float] = Field(default_factory=dict)
    per_seed: Annotated[
        list[ModelTrainingPerSeedScore], Field(min_length=1, max_length=16)
    ]


class ModelTrainingResultResponse(ModelTrainingModel):
    run_id: UUID
    status: RunStatus
    score: float
    eligible: bool
    season: int


class ModelTrainingFaultRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    run_id: UUID
    lease_id: UUID
    scorer_id: Annotated[str, Field(min_length=1, max_length=120)]
    scorer_version: Annotated[str | None, Field(max_length=120)] = None
    gpu_sku: Annotated[str | None, Field(max_length=64)] = None
    error_kind: FaultKind
    detail: Annotated[
        str, Field(min_length=1, max_length=MAX_FAULT_REQUEST_DETAIL_CHARS)
    ]


class ModelTrainingFaultAck(ModelTrainingModel):
    run_id: UUID
    status: RunStatus
    submission_status: SubmissionStatus | None = None
    requeued: bool = False
    credit_refund_queued: bool = False


class ModelTrainingReferenceWork(ModelTrainingModel):
    season: int | None = None
    king_submission_id: UUID | None = None
    king_scores: dict[str, float] = Field(default_factory=dict)
    pending_bases: list[str] = Field(default_factory=list)


# --- admin / Backroom models ------------------------------------------------


class ModelTrainingSettingsRevisionView(ModelTrainingModel):
    revision: int
    parent_revision: int
    scope: str
    settings: ModelTrainingSettings
    settings_valid: bool = True
    reason: str
    actor: str
    created_at: datetime
    checksum: str


class EffectiveModelTrainingSettings(ModelTrainingModel):
    revision: int
    settings: ModelTrainingSettings
    checksum: str
    source: Literal["revision", "default"]
    settings_valid: bool = True


class AdminModelTrainingSettingsResponse(ModelTrainingModel):
    current: list[ModelTrainingSettingsRevisionView]
    history: list[ModelTrainingSettingsRevisionView]
    default: ModelTrainingSettings
    effective: EffectiveModelTrainingSettings


class AdminModelTrainingSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    scope: Literal["*"] = "*"
    expected_revision: Annotated[int, Field(ge=0)]
    settings: ModelTrainingSettings
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)]
    confirmation: Annotated[str, Field(min_length=1, max_length=160)]

    @model_validator(mode="after")
    def _require_complete_policy(self) -> AdminModelTrainingSettingsRequest:
        missing = sorted(
            set(ModelTrainingSettings.model_fields) - self.settings.model_fields_set
        )
        if missing:
            raise ValueError(
                f"whole-object policy required; missing settings fields: {missing}"
            )
        expected = model_training_settings_confirmation(self.settings.mode)
        if self.confirmation != expected:
            raise ValueError(f"confirmation must be exactly {expected!r}")
        return self


class ModelTrainingOperatorActionView(ModelTrainingModel):
    id: int
    action: OperatorAction
    subject: str
    actor: str
    reason: str
    detail: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class AdminModelTrainingRunView(ModelTrainingModel):
    """Run detail without ``lease_id`` (a scorer credential)."""

    run_id: UUID
    kind: RunKind
    submission_id: UUID | None = None
    base_id: str
    season: int
    training_score_version: int
    status: RunStatus
    score: float | None = None
    public_score: float | None = None
    holdout_score: float | None = None
    paired_z: float | None = None
    kl_tok: float | None = None
    recitation_share: float | None = None
    merged_weights_sha256: str | None = None
    eligible: bool = False
    components: dict[str, object] | None = None
    per_seed: list[dict[str, object]] | None = None
    scorer_id: str | None = None
    scorer_version: str | None = None
    gpu_sku: str | None = None
    attempts: int
    lease_expires_at: datetime | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    fault: str | None = None


class AdminModelTrainingRunDetail(ModelTrainingModel):
    run: AdminModelTrainingRunView
    season: ModelTrainingSeasonView | None = None
    king_score: float | None = None


class AdminModelTrainingSubmissionDetail(ModelTrainingModel):
    submission: ModelTrainingSubmissionSummary
    hf_repo: str
    revision: str
    ditto_user_id: str | None = None
    ditto_link_source: str | None = None
    manifest: dict[str, object]
    manifest_sha256: str
    recipe: dict[str, object] | None = None
    screening_detail: dict[str, object] | None = None
    screening_attempts: int
    screening_lease_until: datetime | None = None
    credit_charges: list[ModelTrainingCreditChargeView] = Field(default_factory=list)
    runs: list[AdminModelTrainingRunView] = Field(default_factory=list)
    operator_actions: list[ModelTrainingOperatorActionView] = Field(
        default_factory=list
    )


class AdminModelTrainingSubmissionListResponse(ModelTrainingModel):
    submissions: list[ModelTrainingSubmissionSummary]
    counts_by_status: dict[str, int]
    total: int


class ModelTrainingScorerHeartbeatView(ModelTrainingModel):
    scorer_id: str
    scorer_version: str | None = None
    gpu_sku: str | None = None
    last_poll: str
    first_seen_at: datetime
    last_seen_at: datetime
    live: bool


class AdminModelTrainingScorerStatus(ModelTrainingModel):
    mode: ModelTrainingMode
    season: ModelTrainingSeasonView | None = None
    heartbeats: list[ModelTrainingScorerHeartbeatView]
    queued_runs: int
    leased_runs: int
    screening_submissions: int
    pending_credit_refunds: int
    loop_running: bool
    loop_last_error: str | None = None


class AdminRotateTrainingSeasonRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)]
    confirmation: Annotated[str, Field(min_length=1, max_length=120)]
    promote_leader_to_king: bool = True

    @model_validator(mode="after")
    def _confirm(self) -> AdminRotateTrainingSeasonRequest:
        if self.confirmation != ROTATE_SEASON_CONFIRMATION:
            raise ValueError(
                f"confirmation must be exactly {ROTATE_SEASON_CONFIRMATION!r}"
            )
        return self


class AdminModelTrainingSubmissionActionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    expected_status: SubmissionStatus
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)]
    confirmation: Annotated[str, Field(min_length=1, max_length=120)]
