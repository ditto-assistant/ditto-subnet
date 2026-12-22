"""Optional public telemetry: the validator publishes **aggregate** scoring
stats to a wandb project so miners and researchers can see the subnet's scoring.

Opt-in and **off by default** (``WANDB_MODE=disabled``). What is published is
aggregate-only — per-agent composite + tool/memory means + **per-category**
means, a best-per-miner leaderboard, the weight vector, and per-sweep health
scalars. It deliberately never logs raw per-case ``expected``/``called`` (the
benchmark's answer key), miner tarballs, or any key/secret. See
``ditto-platform/docs/public-telemetry.md`` for the agreed transparency policy.

The wandb import is lazy so the dependency is only needed when enabled; any
init/log failure degrades to a no-op rather than taking down the sweep loop.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from ditto.api_models.validator_weights_fold import WeightsFold

if TYPE_CHECKING:
    from ditto.api_models.validator import ScoreReport

logger = logging.getLogger(__name__)

_VALID_MODES = {"online", "offline", "disabled"}
_MAX_API_KEY_FILE_BYTES = 4096


@dataclass(frozen=True)
class TelemetryConfig:
    """wandb publishing config from ``WANDB_*`` env. Off unless online/offline."""

    mode: str
    project: str
    entity: str | None
    run_name: str | None
    api_key_file: str | None = None

    @property
    def enabled(self) -> bool:
        return self.mode in ("online", "offline")


def parse_telemetry_config_from_env() -> TelemetryConfig:
    """Build the telemetry config from ``WANDB_*`` env vars (default disabled)."""
    mode = os.environ.get("WANDB_MODE", "disabled").strip().lower()
    if mode not in _VALID_MODES:
        mode = "disabled"
    api_key_file = os.environ.get("WANDB_API_KEY_FILE", "").strip() or None
    return TelemetryConfig(
        mode=mode,
        project=os.environ.get("WANDB_PROJECT", "ditto-sn118"),
        entity=os.environ.get("WANDB_ENTITY") or None,
        run_name=os.environ.get("WANDB_RUN_NAME") or None,
        api_key_file=api_key_file,
    )


def _read_api_key_file(path_str: str) -> str | None:
    """Read a trimmed single-line W&B API key from a restricted file.

    Opens the path once, validates metadata via ``os.fstat`` on the opened file
    descriptor, and performs a bounded read from that same descriptor so a
    concurrent path swap (e.g., to a device file) cannot bypass validation or
    exhaust memory.

    Returns ``None`` on any missing, unreadable, overly permissive, empty, or
    multiline file, logging only safe metadata (never the file contents).
    """
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path_str, open_flags)
    except OSError as e:
        logger.warning(
            "WANDB_API_KEY_FILE=%s could not be read (%s); falling back",
            path_str,
            type(e).__name__,
        )
        return None

    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                logger.warning(
                    "WANDB_API_KEY_FILE=%s is not a regular file; falling back",
                    path_str,
                )
                return None

            if os.name == "posix" and (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
                logger.warning(
                    "WANDB_API_KEY_FILE=%s has overly permissive mode %04o "
                    "(group/other permissions must be 0); falling back",
                    path_str,
                    stat.S_IMODE(st.st_mode),
                )
                return None

            if st.st_size > _MAX_API_KEY_FILE_BYTES:
                logger.warning(
                    "WANDB_API_KEY_FILE=%s exceeds maximum key file size; falling back",
                    path_str,
                )
                return None

            raw_bytes = fh.read(_MAX_API_KEY_FILE_BYTES + 1)
            if len(raw_bytes) > _MAX_API_KEY_FILE_BYTES:
                logger.warning(
                    "WANDB_API_KEY_FILE=%s exceeds maximum key file size; falling back",
                    path_str,
                )
                return None

            raw = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        logger.warning(
            "WANDB_API_KEY_FILE=%s could not be read (%s); falling back",
            path_str,
            type(e).__name__,
        )
        return None

    single_line = raw.removesuffix("\n")
    if "\r" in single_line or "\n" in single_line:
        logger.warning(
            "WANDB_API_KEY_FILE=%s must contain a single-line key; falling back",
            path_str,
        )
        return None

    key = single_line.strip()
    if not key:
        logger.warning(
            "WANDB_API_KEY_FILE=%s is empty; falling back",
            path_str,
        )
        return None
    return key


def _resolve_online_api_key(config: TelemetryConfig) -> str | None:
    """Resolve the W&B API key for ``online`` mode.

    Prefers ``WANDB_API_KEY_FILE`` when configured and valid, falling back to
    ``WANDB_API_KEY`` in the environment for rolling coexistence. Never logs
    key material.
    """
    if config.api_key_file:
        file_key = _read_api_key_file(config.api_key_file)
        if file_key is not None:
            return file_key

    raw_env_key = os.environ.get("WANDB_API_KEY", "")
    if "\r" in raw_env_key or "\n" in raw_env_key:
        logger.warning("WANDB_API_KEY must be a single-line key; ignoring env value")
        return None
    env_key = raw_env_key.strip()
    if env_key:
        return env_key
    return None


@dataclass(frozen=True)
class ScoredAgentStat:
    """One agent scored this sweep, reduced to the aggregate shape we publish."""

    miner_hotkey: str
    agent_id: str
    composite: float
    tool_mean: float
    memory_mean: float
    per_category: dict[str, float]
    n: int
    median_ms: int
    seed: int
    run_id: str
    # Aggregate telemetry from the scorer's opaque ``details`` blob. Zero
    # when the scorer predates the field (older bench versions).
    bench_version: int = 0
    injection_attempts: int = 0
    paraphrase_fallbacks: int = 0
    # Observed tool execution (bench_version 2): how many tool cases ran under
    # observed execution vs. were capped (harness didn't use the endpoint), and how
    # many multi-graph isolation cases ran. Zero on scorers without observed execution.
    observed_tool_cases: int = 0
    capped_tool_cases: int = 0
    isolation_cases: int = 0


# Diagnostic kinds are minted by the scorer's allowlist (http_status_503,
# missing_final_text, ...); this only guards the metric-name shape.
_CONFIRMATION_DIAGNOSTIC_KIND = re.compile(r"[a-z0-9_]{1,40}")


@dataclass(frozen=True)
class ConfirmationLongMemDiagnosticsStat:
    """One completed LongMem bundle's allowlisted non-evidence diagnostics.

    Mirrors the scorer's allowlisted ``longmem_diagnostics``: counts only, no
    bodies, identities, or exception text. Purely observational.
    """

    bundle_id: str
    case_count: int
    received_failures: int
    received_failure_kinds: Mapping[str, int]
    received_failure_reader_attempts: int
    received_failure_reader_agent_rejections: int
    received_failure_embedding_dispatches: int
    judge_injection_flagged_cases: int = 0
    judge_injection_signals: Mapping[str, int] = MappingProxyType({})


@dataclass(frozen=True)
class ConfirmationFailureStat:
    """One confirmation slot failure, reduced to low-cardinality diagnostics.

    Deliberately carries no exception text, submitted body, URL, case id, or
    provider detail — only an allowlisted class and the last progress stage the
    slot published. That is enough to localize the failing boundary (seed vs
    run vs report preparation vs signing/submission) without turning telemetry
    into an error-string channel. Purely observational: it never influences
    score, retry ownership, or settlement.
    """

    failure_class: str
    """Allowlisted slug from ``CONFIRMATION_FAILURE_CLASSES``."""
    stage: str
    """Last ``ConfirmationProgressStage`` the slot reached before failing."""
    hand_back_reason: str
    """The protocol reason handed back to Platform."""


@dataclass(frozen=True)
class SweepStats:
    """Everything one sweep contributes to telemetry."""

    sweep_duration_s: float
    queue_depth: int
    failed_count: int
    failures_with_log_tail: int = 0
    """How many of failed_count handed back the harness's own output.

    Aggregate and bounded to a count -- deliberately NOT the output itself. This
    module publishes to a public project so miners and researchers can audit the
    subnet's scoring, under a transparency policy that excludes miner tarballs
    and anything key-shaped; a harness's stdout is one miner's private material
    (it can carry their source through a stack trace) and does not belong here.
    The durable copy lives on the ticket, readable by that miner with a signed
    request and by operators holding backroom:artifact:read.

    A count still answers the question W&B is actually asked after an incident:
    whether a wave of failures is one broken harness or a broken fleet.
    failed_count high with this at zero means the scorer captured nothing
    from any of them -- an infrastructure signature, not a miner one.
    """
    scored: list[ScoredAgentStat] = field(default_factory=list)
    # (miner, composite), highest first
    leaderboard: list[tuple[str, float]] = field(default_factory=list)
    weights: dict[str, float] = field(default_factory=dict)  # miner -> weight
    weights_submitted: bool = False
    weights_due: bool = False
    burn_hotkey: str | None = None
    onchain_last_update_block: int | None = None
    onchain_observed_block: int | None = None
    scoring_sweep: bool = True
    weights_fold: WeightsFold | None = None
    """The pin identity and vector digest this sweep's fold produced."""


def per_category_means(report: ScoreReport) -> dict[str, float]:
    """Mean per-case score grouped by category (aggregate — no per-case detail)."""
    sums: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for case in report.per_case:
        sums[case.category] += case.score
        counts[case.category] += 1
    return {cat: sums[cat] / counts[cat] for cat in sums if counts[cat]}


def _int(value: object) -> int:
    """Coerce a details value to a non-negative int (0 on anything unexpected)."""
    try:
        n = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0
    return n if n >= 0 else 0


def scored_agent_stat(
    miner_hotkey: str, report: ScoreReport, details: dict[str, object] | None = None
) -> ScoredAgentStat:
    """Reduce a full ScoreReport (+ the scorer's opaque details) to the aggregate
    ScoredAgentStat we publish."""
    details = details or {}
    para = details.get("paraphrase")
    fallbacks = _int(para.get("fallback")) if isinstance(para, dict) else 0
    return ScoredAgentStat(
        miner_hotkey=miner_hotkey,
        agent_id=report.run_id,  # opaque handle; the real agent_id stays private
        composite=report.composite,
        tool_mean=report.tool_mean,
        memory_mean=report.memory_mean,
        per_category=per_category_means(report),
        n=report.n,
        median_ms=report.median_ms,
        seed=report.seed,
        run_id=report.run_id,
        bench_version=_int(details.get("bench_version")),
        injection_attempts=_int(details.get("injection_attempts")),
        paraphrase_fallbacks=fallbacks,
        observed_tool_cases=_int(details.get("observed_tool_cases")),
        capped_tool_cases=_int(details.get("capped_tool_cases")),
        isolation_cases=_int(details.get("isolation_cases")),
    )


class ValidatorTelemetry:
    """Publishes aggregate sweep stats to wandb. No-op when disabled/unavailable."""

    def __init__(self, config: TelemetryConfig, *, validator_hotkey: str, netuid: int):
        self._config = config
        self._validator_hotkey = validator_hotkey
        self._netuid = netuid
        self._wandb: Any = None
        self._run: Any = None
        self._step = 0
        self._last_pylon_acceptance_at: float | None = None
        self._confirmation_failures: defaultdict[str, int] = defaultdict(int)
        if config.enabled:
            self._init_run()

    def _init_run(self) -> None:
        api_key: str | None = None
        if self._config.mode == "online":
            api_key = _resolve_online_api_key(self._config)
            if api_key is None:
                logger.warning(
                    "WANDB_MODE=online but no valid W&B API key was configured via "
                    "WANDB_API_KEY_FILE or WANDB_API_KEY; telemetry disabled"
                )
                return

        try:
            import wandb  # lazy: only needed when enabled
        except ImportError:
            logger.warning(
                "WANDB_MODE=%s but wandb is not installed; telemetry disabled "
                "(pip install wandb)",
                self._config.mode,
            )
            return

        if self._config.mode == "online" and api_key is not None:
            try:
                logged_in = wandb.login(key=api_key, relogin=True)
            except Exception as e:  # noqa: BLE001 - never let telemetry kill the loop
                logger.warning(
                    "wandb login failed (%s); telemetry disabled",
                    type(e).__name__,
                )
                self._run = None
                return
            if logged_in is False:
                logger.warning("wandb login returned False; telemetry disabled")
                self._run = None
                return

        try:
            self._run = wandb.init(
                project=self._config.project,
                entity=self._config.entity,
                name=self._config.run_name or f"validator-{self._validator_hotkey[:8]}",
                mode=self._config.mode,
                config={
                    "validator_hotkey": self._validator_hotkey,
                    "netuid": self._netuid,
                },
                reinit=False,
            )
            self._wandb = wandb
            logger.info(
                "wandb telemetry enabled: project=%s mode=%s",
                self._config.project,
                self._config.mode,
            )
        except Exception as e:  # noqa: BLE001 - never let telemetry kill the loop
            logger.warning(
                "wandb init failed (%s); telemetry disabled", type(e).__name__
            )
            self._run = None

    @property
    def enabled(self) -> bool:
        return self._run is not None

    def record_sweep(self, stats: SweepStats) -> None:
        """Log one sweep's aggregate scalars + tables. Swallows all errors."""
        if self._run is None:
            return
        try:
            self._log_sweep(stats)
        except Exception as e:  # noqa: BLE001 - telemetry must never break scoring
            logger.warning("wandb log failed (continuing): %s", e)

    def record_failure_detail(self, detail: str | None) -> None:
        """Log the same stable failure code the ticket stores. Swallows errors."""
        if self._run is None or not detail:
            return
        try:
            admission = None
            prefix = "inference_request_rejected:"
            if detail.startswith(prefix):
                admission = detail.removeprefix(prefix)
            self._wandb.log(
                {
                    "failure/detail": detail,
                    "failure/admission_code": admission or detail,
                },
                step=self._step,
            )
            self._step += 1
        except Exception as e:  # noqa: BLE001 - telemetry must never break scoring
            logger.warning("wandb failure log failed (continuing): %s", e)

    def record_confirmation_failure(self, stat: ConfirmationFailureStat) -> None:
        """Log one confirmation slot failure. Swallows all errors.

        Without this, every non-deadline confirmation failure collapses into the
        opaque ``execution_failed`` hand-back and the exception is visible only
        in a validator's own host logs — which is unreachable for the managed
        fleet, so a lane can fail on every attempt with no fleet-wide signal.
        """
        if self._run is None:
            return
        try:
            self._log_confirmation_failure(stat)
        except Exception as e:  # noqa: BLE001 - telemetry must never break scoring
            logger.warning("wandb confirmation log failed (continuing): %s", e)

    def record_confirmation_longmem_diagnostics(
        self, stat: ConfirmationLongMemDiagnosticsStat
    ) -> None:
        """Log one completed bundle's received-failure histogram. Swallows errors.

        A bundle that completes as an official zero because every ``/run``
        returned an unjudgeable response looks, from Platform, exactly like an
        execution outage. This is the only fleet-wide signal saying which
        boundary the submitted harness failed at and whether it ever attempted
        the frozen reader.
        """
        if self._run is None:
            return
        try:
            self._log_confirmation_longmem_diagnostics(stat)
        except Exception as e:  # noqa: BLE001 - telemetry must never break scoring
            logger.warning(
                "wandb confirmation diagnostics log failed (continuing): %s", e
            )

    def _log_confirmation_longmem_diagnostics(
        self, stat: ConfirmationLongMemDiagnosticsStat
    ) -> None:
        wandb = self._wandb
        payload: dict[str, Any] = {
            "confirmation/longmem_bundle_id": stat.bundle_id,
            "confirmation/longmem_case_count": stat.case_count,
            "confirmation/longmem_received_failures": stat.received_failures,
            "confirmation/longmem_received_failure_reader_attempts": (
                stat.received_failure_reader_attempts
            ),
            "confirmation/longmem_received_failure_reader_agent_rejections": (
                stat.received_failure_reader_agent_rejections
            ),
            "confirmation/longmem_received_failure_embedding_dispatches": (
                stat.received_failure_embedding_dispatches
            ),
            "confirmation/longmem_judge_injection_flagged_cases": (
                stat.judge_injection_flagged_cases
            ),
        }
        for kind, count in sorted(stat.received_failure_kinds.items()):
            if _CONFIRMATION_DIAGNOSTIC_KIND.fullmatch(kind) is None:
                # The scorer allowlists kinds; refuse to mint a metric name from
                # anything that does not look like one.
                continue
            payload[f"confirmation/longmem_received_failure_kinds/{kind}"] = count
        for signal, count in sorted(stat.judge_injection_signals.items()):
            if _CONFIRMATION_DIAGNOSTIC_KIND.fullmatch(signal) is None:
                continue
            payload[f"confirmation/longmem_judge_injection_signals/{signal}"] = count
        wandb.log(payload, step=self._step)
        self._step += 1

    def _log_confirmation_failure(self, stat: ConfirmationFailureStat) -> None:
        wandb = self._wandb
        self._confirmation_failures[stat.failure_class] += 1
        wandb.log(
            {
                "confirmation/failure_class": stat.failure_class,
                "confirmation/failure_stage": stat.stage,
                "confirmation/hand_back_reason": stat.hand_back_reason,
                "confirmation/failure_total": sum(self._confirmation_failures.values()),
                f"confirmation/failures_by_class/{stat.failure_class}": (
                    self._confirmation_failures[stat.failure_class]
                ),
            },
            step=self._step,
        )
        self._step += 1

    def _log_sweep(self, stats: SweepStats) -> None:
        wandb = self._wandb
        payload: dict[str, Any] = {}
        if stats.scoring_sweep:
            payload.update(
                {
                    "sweep/duration_s": stats.sweep_duration_s,
                    "sweep/queue_depth": stats.queue_depth,
                    "sweep/scored_count": len(stats.scored),
                    "sweep/failed_count": stats.failed_count,
                    "sweep/failures_with_log_tail": stats.failures_with_log_tail,
                }
            )

        now = time.time()
        if stats.weights_due:
            miner_weights = {
                hotkey: weight
                for hotkey, weight in stats.weights.items()
                if hotkey != stats.burn_hotkey and weight > 0.0
            }
            burn_share = (
                stats.weights.get(stats.burn_hotkey, 0.0)
                if stats.burn_hotkey is not None
                else 0.0
            )
            safe_idle = bool(stats.weights) and not miner_weights and burn_share > 0.0
            if stats.weights_submitted:
                self._last_pylon_acceptance_at = now
            payload.update(
                {
                    # These describe the latest *due* weight attempt. Omitting
                    # them on ordinary scoring sweeps keeps W&B from replacing a
                    # real hourly success with a misleading zero every two minutes.
                    # Pylon accepts and durably schedules the request; with
                    # commit-reveal enabled this is not yet proof that the
                    # weight vector is visible on-chain.
                    "weights/pylon_accepted": int(stats.weights_submitted),
                    "weights/status": (
                        "pylon_accepted_safe_idle"
                        if stats.weights_submitted and safe_idle
                        else "pylon_accepted_miner_weights"
                        if stats.weights_submitted
                        else "pylon_rejected"
                    ),
                    "weights/idle_burn": int(stats.weights_submitted and safe_idle),
                    "weights/miner_count": len(miner_weights),
                    "weights/burn_share": burn_share,
                    "ledger/positive_miner_count": len(stats.leaderboard),
                    "ledger/champion_composite": (
                        stats.leaderboard[0][1] if stats.leaderboard else 0.0
                    ),
                }
            )
            if stats.onchain_last_update_block is not None:
                payload["weights/onchain_last_update_block"] = (
                    stats.onchain_last_update_block
                )
            if stats.onchain_observed_block is not None:
                payload["weights/onchain_observed_block"] = stats.onchain_observed_block
            if stats.weights_fold is not None:
                fold = stats.weights_fold
                payload["weights/vector_digest"] = fold.vector_digest
                if fold.epoch_index is not None:
                    payload["weights/epoch_index"] = fold.epoch_index
                if fold.ledger_digest is not None:
                    payload["weights/ledger_digest"] = fold.ledger_digest
                if fold.champion_agent_id is not None:
                    payload["weights/champion_agent_id"] = str(fold.champion_agent_id)
            if (
                stats.onchain_last_update_block is not None
                and stats.onchain_observed_block is not None
            ):
                payload["weights/onchain_age_blocks"] = max(
                    0,
                    stats.onchain_observed_block - stats.onchain_last_update_block,
                )
        if self._last_pylon_acceptance_at is not None:
            payload["weights/last_pylon_acceptance_unix"] = (
                self._last_pylon_acceptance_at
            )
            payload["weights/last_pylon_acceptance_age_seconds"] = max(
                0.0, now - self._last_pylon_acceptance_at
            )

        if stats.scoring_sweep:
            scores_tbl = wandb.Table(
                columns=[
                    "miner",
                    "agent",
                    "composite",
                    "tool_mean",
                    "memory_mean",
                    "n",
                    "median_ms",
                    "seed",
                    "run_id",
                    "bench_version",
                    "injection_attempts",
                    "paraphrase_fallbacks",
                    "observed_tool_cases",
                    "capped_tool_cases",
                    "isolation_cases",
                ]
            )
            cat_tbl = wandb.Table(columns=["miner", "agent", "category", "mean"])
            for s in stats.scored:
                scores_tbl.add_data(
                    s.miner_hotkey,
                    s.agent_id,
                    s.composite,
                    s.tool_mean,
                    s.memory_mean,
                    s.n,
                    s.median_ms,
                    s.seed,
                    s.run_id,
                    s.bench_version,
                    s.injection_attempts,
                    s.paraphrase_fallbacks,
                    s.observed_tool_cases,
                    s.capped_tool_cases,
                    s.isolation_cases,
                )
                for category, mean in sorted(s.per_category.items()):
                    cat_tbl.add_data(s.miner_hotkey, s.agent_id, category, mean)

            payload["scores"] = scores_tbl
            payload["category_means"] = cat_tbl
        if stats.weights_due:
            champion = (
                max(miner_weights, key=lambda hotkey: miner_weights[hotkey])
                if miner_weights
                else None
            )
            lb_tbl = wandb.Table(columns=["rank", "miner", "composite"])
            for rank, (miner, composite) in enumerate(stats.leaderboard, start=1):
                lb_tbl.add_data(rank, miner, composite)

            w_tbl = wandb.Table(columns=["miner", "weight", "role"])
            for miner, weight in sorted(stats.weights.items(), key=lambda kv: -kv[1]):
                role = (
                    "burn"
                    if miner == stats.burn_hotkey
                    else "champion"
                    if miner == champion
                    else "tail"
                )
                w_tbl.add_data(miner, weight, role)
            payload["leaderboard"] = lb_tbl
            payload["weights"] = w_tbl
        wandb.log(payload, step=self._step)
        self._step += 1

    def close(self) -> None:
        if self._run is not None:
            try:
                self._run.finish()
            except Exception as e:  # noqa: BLE001
                logger.warning("wandb finish failed: %s", e)
            finally:
                self._run = None


def build_telemetry(
    config: TelemetryConfig, *, validator_hotkey: str, netuid: int
) -> ValidatorTelemetry:
    """Construct the telemetry sink (a no-op instance when disabled)."""
    return ValidatorTelemetry(config, validator_hotkey=validator_hotkey, netuid=netuid)
