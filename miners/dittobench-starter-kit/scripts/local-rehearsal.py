#!/usr/bin/env python3
"""Run a miner harness through self-contained local DittoBench practice."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import rehearsal_cost  # noqa: E402  (sibling module: bench 16 priced cost estimate)
import rehearsal_gates  # noqa: E402  (sibling module: the public v13 gate replay)

DEFAULT_KIT_DIR = SCRIPT_DIR.parent
REPO_ROOT = DEFAULT_KIT_DIR.parents[1]
API_DIR = REPO_ROOT / "services" / "dittobench-api"
LONGMEM_DIR = API_DIR / "integrations" / "longmemeval"
# Live SN118 scoring contract. Without --bench-version the rehearsal reads
# Platform's active_version from the public rollout endpoint at run time; this
# constant is only the offline fallback. Keep it at the activated version
# (Backroom get_benchmark_rollout_control); do not confuse with research
# CurrentBenchVersion (still v8).
LIVE_SCORING_BENCH_VERSION = 20
PUBLIC_ROLLOUT_URL = "https://dittobench.ai/api/v1/public/bench/rollout"
# Override (or set to "off" to skip the lookup) for air-gapped rehearsals.
PUBLIC_ROLLOUT_URL_ENV = "DITTOBENCH_PUBLIC_ROLLOUT_URL"
MIN_BENCH_VERSION = 8
# Bench 20 is the live scoring contract (activated 2026-12-19): the
# generalization contract on the dueling bench (25% datagen + 5 x 15% generator
# slice with datagen qualifier, priced-cost-v3, v20 breaker families, and
# policy 20 seed-sensitivity floor). The harness wire stays 9.
# Inclusive ceiling; tracks the shared MAX_SUPPORTED_BENCH_VERSION that
# ditto/tests/test_bench_version_pins.py diffs across every layer.
MAX_BENCH_VERSION = 20
# Bench 16+ canonical runs are a datagen half plus a five-column generator
# slice (research/dittobench-datagen/docs/dueling-bench.md). A local rehearsal
# at 16+ builds its own slice from the PUBLIC default generator only: miner
# generators stay private until their source is released.
DUELING_MIN_BENCH_VERSION = 16
DUELING_SLICE_COLUMNS = 5
DUELING_SLICE_MODE = "dueling-slice-v1"
GENERATOR_KIT_DIR = REPO_ROOT / "miners" / "dittobench-generator-starter-kit"
# The default generator's packs are bound to a hotkey. Live slices use the
# registered default generator's; a local slice uses this well-known public
# development key (Substrate "Alice"), never a real miner's.
LOCAL_SLICE_GENERATOR_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
# Environment variables the harness honours only during a local rehearsal.
COMPLETION_LOG_ENV = "DITTOBENCH_COMPLETION_LOG"
# The kit's `answer` slot is off by default (the wire stays at bench 9, so a
# default-on slot would change grading); `--gates` turns it on so the
# v13 slot rules are exercised locally. Mirrors src/v13.rs ANSWER_SLOT_ENV.
ANSWER_SLOT_ENV = "DITTOBENCH_ANSWER_SLOT"
LONGMEM_DATASET_SHA256 = (
    "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
)
LONGMEM_DATASET_REVISION = "98d7416c24c778c2fee6e6f3006e7a073259d48f"
LONGMEM_DATASET_URL = (
    "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
    f"{LONGMEM_DATASET_REVISION}/longmemeval_s_cleaned.json"
)
LONGMEM_CONDITION = "longmemeval-s-cleaned-native-memory-tools-v2"
TERMINAL_STATUSES = {"done", "failed"}
# The published runtime envelope (docs/RUNTIME-ENVELOPE.md). A standalone
# starter-kit checkout lacks the monorepo copy and uses these fallbacks, which
# mirror the published values.
RUNTIME_ENVELOPE_PATH = (
    REPO_ROOT
    / "packages"
    / "ditto-screening-protocol"
    / "ditto_screening_protocol"
    / "data"
    / "runtime_envelope.json"
)
_ENVELOPE_FALLBACK = {"memory_limit_mib": 2048, "cpus": 2, "case_concurrency": 8}
MEMORY_WARN_FRACTION = 0.85
SECRET_PATTERNS = (
    re.compile(r"sk-or-v1-[A-Za-z0-9_-]+"),
    re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s]+"),
)


class RehearsalError(RuntimeError):
    """An actionable local-rehearsal failure."""


_JUDGE_EVALUATOR: Any = None


def judge_evaluator() -> Any:
    """Load the judge identity shared with the production LongMemEval lane.

    The evaluator is Ditto's fork of LongMemEval, not upstream. Upstream
    hard-codes the retiring gpt-4o judge and pins max_tokens=10, which makes a
    reasoning judge return an empty completion that upstream silently scores
    "no" on every question. The fork raises the bound, refuses an empty
    completion, and leaves the five prompt templates byte-identical. See
    services/dittobench-api/integrations/longmemeval/judge_evaluator.py and
    docs/longmemeval-benchmark/judge-evaluator/.

    Loaded lazily: that module lives in the monorepo under
    services/dittobench-api, which a standalone starter-kit checkout does not
    have. Imported at module scope it would fail before ``parse_args`` ran, so
    even ``--help`` would die with a traceback instead of reaching the
    actionable ``API_DIR`` check in ``run``.
    """
    global _JUDGE_EVALUATOR
    if _JUDGE_EVALUATOR is None:
        if str(LONGMEM_DIR) not in sys.path:
            sys.path.insert(0, str(LONGMEM_DIR))
        try:
            import judge_evaluator as module
        except ImportError as exc:
            raise RehearsalError(
                "the LongMemEval judge identity ships with the ditto-subnet "
                f"monorepo; missing {LONGMEM_DIR / 'judge_evaluator.py'}"
            ) from exc
        _JUDGE_EVALUATOR = module
    return _JUDGE_EVALUATOR


def longmem_judge_image() -> str:
    return f"ditto-longmemeval-judge:{judge_evaluator().FORK_REVISION[:12]}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Build the starter harness and local DittoBench API, run a "
            "rehearsal with validator-observed tools against the live scoring "
            "bench version, print the report, and optionally append the "
            "separate LongMemEval-S score."
        )
    )
    parser.add_argument(
        "--starter-kit",
        type=Path,
        default=DEFAULT_KIT_DIR,
        help="starter-kit checkout to build and test",
    )
    parser.add_argument(
        "--run-size",
        choices=("small", "medium", "full"),
        default="small",
        help="dataset envelope to run (default: small smoke profile)",
    )
    parser.add_argument(
        "--bench-version",
        type=int,
        default=None,
        help=(
            "DittoBench contract to generate and score (default: the live SN118 "
            "scoring version from the public rollout endpoint, falling back to "
            f"{LIVE_SCORING_BENCH_VERSION} offline)"
        ),
    )
    parser.add_argument(
        "--seed",
        type=int,
        help="pin the generated dataset; omit for a fresh random seed",
    )
    parser.add_argument(
        "--no-slice",
        action="store_true",
        help=(
            "at bench 16+, score the datagen half only instead of building a "
            "local generator slice from the public default generator"
        ),
    )
    parser.add_argument(
        "--slice-sandbox",
        choices=("local", "docker"),
        default="local",
        help=(
            "where the public default generator runs while building the local "
            "slice (default: local; docker isolates it like the live scorer)"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=7200,
        help="maximum scoring time in seconds (default: 7200)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="write the combined Bench and optional LongMemEval report as JSON",
    )
    parser.add_argument(
        "--gates",
        action="store_true",
        help=(
            "replay the public Bench v13 gates (catalog-present + safe harbor, "
            "swallowed call, provenance normaliser, causal gate, twin/pair "
            "post-pass) against the run and print per-case notes; shadow only"
        ),
    )
    parser.add_argument(
        "--keep-artifacts",
        type=Path,
        help=(
            "copy the pass-off dataset artifact, transcript, completion log, and "
            "gate result into this directory for an offline re-run "
            "(scripts/rehearsal_gates.py)"
        ),
    )
    parser.add_argument(
        "--no-cost-meter",
        action="store_true",
        help=(
            "do not route the harness's chat through the local cost meter; the "
            "bench 16 priced cost estimate is then not printed"
        ),
    )
    parser.add_argument(
        "--longmem-eval",
        action="store_true",
        help="also run the pinned native-memory-tools LongMemEval-S condition",
    )
    parser.add_argument(
        "--longmem-limit",
        type=int,
        help="limit LongMemEval questions; omit for the official 500-question set",
    )
    parser.add_argument(
        "--longmem-shards",
        type=int,
        default=5,
        help="isolated harness stores for LongMemEval (default: 5, max: 10)",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if not 1 <= args.longmem_shards <= 10:
        parser.error("--longmem-shards must be between 1 and 10")
    if args.longmem_limit is not None and not 1 <= args.longmem_limit <= 500:
        parser.error("--longmem-limit must be between 1 and 500")
    if args.longmem_limit is not None and not args.longmem_eval:
        parser.error("--longmem-limit requires --longmem-eval")
    if args.bench_version is not None and not (
        MIN_BENCH_VERSION <= args.bench_version <= MAX_BENCH_VERSION
    ):
        parser.error(
            f"--bench-version must be between {MIN_BENCH_VERSION} and "
            f"{MAX_BENCH_VERSION}"
        )
    if args.keep_artifacts is not None and not args.gates:
        parser.error("--keep-artifacts requires --gates")
    return args


def require_command(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise RehearsalError(
            f"required command is not installed or not on PATH: {name}"
        )
    return path


def reserve_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def reserve_ports(count: int) -> list[int]:
    ports: set[int] = set()
    while len(ports) < count:
        ports.add(reserve_port())
    return list(ports)


def request_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 10,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            decoded = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RehearsalError(
            f"{method} {url} returned HTTP {exc.code}: {detail}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RehearsalError(f"{method} {url} failed: {exc}") from exc
    if not isinstance(decoded, dict):
        raise RehearsalError(f"{method} {url} returned a non-object JSON response")
    return decoded


def fetch_live_bench_version(url: str, *, timeout: float = 5) -> int | None:
    """Platform's activated scoring version from the public rollout endpoint,
    or None when it cannot be read (offline, CDN error, malformed body)."""
    request = urllib.request.Request(
        url,
        # An explicit User-Agent: the CDN refuses urllib's default one.
        headers={
            "Accept": "application/json",
            "User-Agent": "ditto-local-rehearsal/1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            decoded = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    version = decoded.get("active_version") if isinstance(decoded, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    return version


def resolve_bench_version(requested: int | None) -> int:
    """The contract to rehearse: an explicit --bench-version, else the live
    scoring version, else the offline fallback. A live version newer than this
    checkout can run fails loudly instead of rehearsing an older contract."""
    if requested is not None:
        return requested
    url = os.environ.get(PUBLIC_ROLLOUT_URL_ENV, PUBLIC_ROLLOUT_URL).strip()
    live = None if url.lower() in ("", "off") else fetch_live_bench_version(url)
    if live is None:
        print(
            "could not read the live scoring bench version; using the offline "
            f"fallback {LIVE_SCORING_BENCH_VERSION} (pass --bench-version to pin)",
            file=sys.stderr,
        )
        return LIVE_SCORING_BENCH_VERSION
    if not MIN_BENCH_VERSION <= live <= MAX_BENCH_VERSION:
        raise RehearsalError(
            f"live SN118 scoring is bench {live}, but this checkout rehearses "
            f"bench {MIN_BENCH_VERSION}-{MAX_BENCH_VERSION}; update ditto-subnet "
            "or pass --bench-version explicitly"
        )
    if live != LIVE_SCORING_BENCH_VERSION:
        print(
            f"live scoring is bench {live} (this checkout's offline fallback is "
            f"{LIVE_SCORING_BENCH_VERSION}); rehearsing bench {live}",
            file=sys.stderr,
        )
    return live


def write_report(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".tmp-{secrets.token_hex(8)}")
    try:
        temporary.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def wait_for_health(
    base_url: str,
    process: subprocess.Popen[bytes],
    *,
    timeout: float = 300,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RehearsalError(
                f"process exited with status {process.returncode} before "
                f"{base_url}/health was ready"
            )
        try:
            health = request_json(f"{base_url}/health", timeout=1)
            if health.get("status") == "ok":
                return
        except RehearsalError:
            pass
        time.sleep(0.25)
    raise RehearsalError(f"timed out waiting for {base_url}/health")


def submit_body(
    run_size: str,
    harness_url: str,
    seed: int | None,
    bench_version: int = LIVE_SCORING_BENCH_VERSION,
    slice_bytes: bytes | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "bench_version": bench_version,
        "harness_url": harness_url,
        "run_size": run_size,
    }
    if seed is not None:
        body["seed"] = seed
    if slice_bytes is not None:
        if seed is None:
            raise RehearsalError("a local dueling slice is built for an explicit seed")
        body.update(
            {
                "dueling_slice_mode": DUELING_SLICE_MODE,
                "dueling_slice_bytes": base64.b64encode(slice_bytes).decode("ascii"),
                "expected_slice_sha256": hashlib.sha256(slice_bytes).hexdigest(),
                # Every local column is the public default generator (owner
                # ""), so nothing is masked and the composite averages all 5.
                "dueling_owner_key": "",
            }
        )
    return body


def uses_dueling_slice(args: argparse.Namespace) -> bool:
    return args.bench_version >= DUELING_MIN_BENCH_VERSION and not args.no_slice


def local_slice_pins(bench_version: int) -> dict[str, Any]:
    """Season pins for a local slice: every column is the public default
    generator, at the newest pack policy a season at ``bench_version``
    accepts (policy N, which the default generator declares when offered)."""
    return {
        "season_id": str(uuid.uuid4()),
        "columns": [
            {
                "column_id": f"c{index}",
                "submission_id": "default",
                "owner_key": "",
                "miner_hotkey": LOCAL_SLICE_GENERATOR_HOTKEY,
                "tree_sha256": "",
                "grading_bench_version": bench_version,
                "public_default": True,
                "substituted": False,
            }
            for index in range(DUELING_SLICE_COLUMNS)
        ],
    }


def local_slice_command(
    challenge_scorer: Path,
    *,
    pins_path: Path,
    out_path: Path,
    run_seed: int,
    bench_version: int,
    sandbox: str,
    season_secret: str,
    anchor_block_hash: str,
) -> list[str]:
    """``challenge-scorer reproduce-slice`` with a throwaway season.

    The season secret and anchor are fresh random values that exist only for
    this rehearsal, so the slice seeds derive through the same primitives as a
    live season (``SeasonSeed``, ``SliceSeed``) without touching a real one.
    """
    command = [
        str(challenge_scorer),
        "reproduce-slice",
        "-season-secret",
        season_secret,
        "-season-index",
        "0",
        "-anchor-block-hash",
        anchor_block_hash,
        "-run-seed",
        str(run_seed),
        "-bench-version",
        str(bench_version),
        "-pins",
        str(pins_path),
        "-sandbox",
        sandbox,
        "-out",
        str(out_path),
    ]
    for index in range(DUELING_SLICE_COLUMNS):
        command += ["-source", f"c{index}={GENERATOR_KIT_DIR}"]
    return command


def _run_local_slice(
    command: list[str], *, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=API_DIR,
        env=sanitized_build_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def build_local_slice(
    tmp: Path, *, run_seed: int, bench_version: int, sandbox: str, timeout: float
) -> bytes:
    """Build the run's generator slice from the public default generator."""
    if not GENERATOR_KIT_DIR.is_dir():
        raise RehearsalError(
            "a bench 16+ local slice needs the public default generator at "
            f"{GENERATOR_KIT_DIR}; run --no-slice to score the datagen half only"
        )
    challenge_scorer = tmp / "challenge-scorer"
    try:
        subprocess.run(
            ["go", "build", "-o", str(challenge_scorer), "./cmd/challenge-scorer"],
            cwd=API_DIR,
            env=sanitized_build_env(),
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        detail = getattr(exc, "stderr", None) or getattr(exc, "stdout", None) or str(exc)
        raise RehearsalError(
            "building challenge-scorer for the local dueling slice failed "
            "(rerun with --no-slice to score the datagen half only): "
            + redact(str(detail).strip()[-2000:])
        ) from exc
    pins_path = tmp / "slice-pins.json"
    pins_path.write_text(json.dumps(local_slice_pins(bench_version)))
    out_path = tmp / "slice.json"
    try:
        result = _run_local_slice(
            local_slice_command(
                challenge_scorer,
                pins_path=pins_path,
                out_path=out_path,
                run_seed=run_seed,
                bench_version=bench_version,
                sandbox=sandbox,
                season_secret=secrets.token_hex(32),
                anchor_block_hash="0x" + secrets.token_hex(32),
            ),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RehearsalError(
            f"building the local dueling slice did not finish within {int(timeout)} "
            "seconds; rerun with --no-slice to score the datagen half only"
        ) from exc
    except OSError as exc:
        raise RehearsalError(
            "could not start challenge-scorer for the local dueling slice "
            f"({redact(str(exc))}); rerun with --no-slice to score the datagen "
            "half only"
        ) from exc
    if result.returncode != 0:
        raise RehearsalError(
            "building the local dueling slice failed: "
            + redact((result.stderr or result.stdout).strip()[-2000:])
        )
    raw = out_path.read_bytes()
    digest = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if digest != hashlib.sha256(raw).hexdigest():
        raise RehearsalError("local dueling slice digest does not match its bytes")
    return raw


def format_dueling_summary(report: dict[str, Any]) -> str:
    """The composite's two halves and each generator column's mean."""
    dueling = (report.get("details") or {}).get("dueling")
    if not isinstance(dueling, dict):
        return ""
    lines = [
        "",
        "--- dueling (bench 16+: datagen half + generator slice) ---",
        f"datagen_raw:         {float(dueling.get('datagen_raw') or 0):.3f}",
        f"datagen_gate:        {float(dueling.get('datagen_gate') or 0):.3f}",
        f"column_weight:       {float(dueling.get('column_weight') or 0):.3f}",
    ]
    if dueling.get("datagen_qualifier") is not None:
        # Bench 19+: min(1, datagen_raw / 0.8) scales the whole composite.
        lines.append(
            f"datagen_qualifier:   {float(dueling['datagen_qualifier']):.3f}"
            " (bench 19+: min(1, datagen_raw / 0.8))"
        )
    lines += [
        f"composite_stderr:    {float(dueling.get('composite_stderr') or 0):.3f}",
    ]
    for column in dueling.get("columns") or []:
        n = int(column.get("n") or 0)
        mean = float(column.get("sum") or 0) / n if n else 0.0
        tag = " (substituted)" if column.get("substituted") else ""
        lines.append(
            f"column {column.get('column_id', '?')}:           mean {mean:.3f} over "
            f"{n} cases, policy v{column.get('grading_bench_version', '?')}{tag}"
        )
    lines += [
        "Every local column is the PUBLIC default generator. Live seasons pin",
        "the top eligible miner generators, whose cases stay private until",
        "their source is released; expect different, usually harder, columns.",
    ]
    return "\n".join(lines)


def poll_run(api_url: str, run_id: str, *, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_progress: tuple[Any, Any, Any] | None = None
    while time.monotonic() < deadline:
        run = request_json(f"{api_url}/v1/runs/{run_id}")
        status = run.get("status")
        progress = run.get("progress") or {}
        current = (progress.get("stage"), progress.get("done"), progress.get("total"))
        if current != last_progress:
            stage, done, total = current
            if stage:
                print(f"{stage}: {done or 0}/{total or 0}", flush=True)
            last_progress = current
        if status in TERMINAL_STATUSES:
            return run
        time.sleep(1)
    raise RehearsalError(f"run {run_id} did not finish within {int(timeout)} seconds")


def format_summary(run: dict[str, Any]) -> str:
    report = run.get("report") or {}
    details = report.get("details") or {}
    bench_version = report.get("bench_version", run.get("bench_version", "unknown"))
    run_size = run.get("run_size") or details.get("run_size") or "unknown"
    lines = [
        "",
        f"=== DittoBench local rehearsal ({run.get('run_id', 'unknown')}) ===",
        f"bench_version:       {bench_version}",
        f"run_size:            {run_size}",
        f"seed:                {report.get('seed', run.get('seed', 'unknown'))}",
        f"dataset_sha256:      {details.get('dataset_sha256', 'unknown')}",
        f"composite:           {float(report.get('composite', 0)):.3f}",
        f"tool_mean:           {float(report.get('tool_mean', 0)):.3f}",
        f"memory_mean:         {float(report.get('memory_mean', 0)):.3f}",
        f"observed_tool_cases: {details.get('observed_tool_cases', 0)}",
        f"capped_tool_cases:   {details.get('capped_tool_cases', 0)}",
        "",
        "This run used the real local generator, staged seeding, scorer, and",
        "validator-visible tool endpoint. It is still a rehearsal, not submission",
        "certification: chat and embeddings came from your local .env, and no",
        "screened container or ticket-bound platform inference was used.",
        "`cargo run -- evaluate` is a different, name-only scorer and will not",
        "match this report.",
    ]
    return "\n".join(lines)


def format_longmem_summary(result: dict[str, Any]) -> str:
    scope = "full condition" if result["full_condition"] else "partial practice"
    return "\n".join(
        [
            "",
            f"=== LongMemEval-S ({scope}) ===",
            f"condition: {result['condition']}",
            f"judge:     {result['judge_model']} @{result['judge_route_provider']}",
            f"correct:   {result['correct']}/{result['n']}",
            f"accuracy:  {result['accuracy']:.6f}",
            f"abstention:{result['abstention_correct']}/{result['abstention_n']}",
            "",
            "LongMemEval is a separate offline adapter score. It is not folded",
            "into the Bench composite, KOTH rank, confirmation, or payout.",
            "",
            "This judge matches the one SN118 scores with in production. It is",
            "NOT LongMemEval's official gpt-4o judge, so this number is not an",
            "official-protocol LongMemEval score and must not be compared with",
            "published LongMemEval results.",
        ]
    )


def redact(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(r"\1[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text


def log_tail(path: Path, lines: int = 80) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return redact("\n".join(content[-lines:]))


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except ProcessLookupError:
        return
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def longmem_dataset_cache_path() -> Path:
    cache_root = Path(
        os.environ.get("DITTO_CACHE_DIR", str(Path.home() / ".cache" / "ditto"))
    )
    return (
        cache_root
        / "longmemeval"
        / LONGMEM_DATASET_REVISION
        / "longmemeval_s_cleaned.json"
    )


def ensure_longmem_dataset() -> Path:
    destination = longmem_dataset_cache_path()
    if destination.is_file() and sha256_file(destination) == LONGMEM_DATASET_SHA256:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = destination.with_suffix(f".download-{secrets.token_hex(8)}")
    print("downloading the pinned cleaned LongMemEval-S dataset...", flush=True)
    try:
        request = urllib.request.Request(
            LONGMEM_DATASET_URL,
            headers={"User-Agent": "ditto-practice/1"},
        )
        with (
            urllib.request.urlopen(request, timeout=300) as response,
            temporary.open("wb") as output,
        ):
            shutil.copyfileobj(response, output, length=1024 * 1024)
        if sha256_file(temporary) != LONGMEM_DATASET_SHA256:
            raise RehearsalError(
                "downloaded LongMemEval dataset failed SHA-256 verification"
            )
        os.chmod(temporary, 0o600)
        os.replace(temporary, destination)
        return destination
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        raise RehearsalError(f"download LongMemEval dataset failed: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def sanitized_build_env() -> dict[str, str]:
    environment = os.environ.copy()
    for name in ("OPENROUTER_API_KEY", "CHUTES_API_KEY"):
        environment.pop(name, None)
    return environment


def scorer_environment(tmp: Path, broker_port: int) -> dict[str, str]:
    """Build the local scorer environment without inheriting provider secrets."""
    private_dir = tmp / "private-projections"
    artifact_dir = tmp / "artifacts"
    private_dir.mkdir(mode=0o700)
    private_dir.chmod(0o700)
    artifact_dir.mkdir(mode=0o700)
    artifact_dir.chmod(0o700)

    environment = os.environ.copy()
    environment.pop("OPENROUTER_API_KEY", None)
    environment.pop("CHUTES_API_KEY", None)
    environment["DITTOBENCH_ALLOW_PRIVATE_HARNESS"] = "1"
    environment["DITTOBENCH_BROKER_PORT"] = str(broker_port)
    environment["DITTOBENCH_PRIVATE_ARTIFACT_DIR"] = str(private_dir)
    environment["DITTOBENCH_ARTIFACT_DIR"] = str(artifact_dir)
    # Validators overlap this many /run calls on one harness, so practice does
    # too: a harness that shares state across concurrent cases, or whose peak
    # memory is the sum of eight cases, must fail here first. An explicit
    # DITTOBENCH_V8_CASE_CONCURRENCY still wins (with a warning in run()).
    environment.setdefault(
        "DITTOBENCH_V8_CASE_CONCURRENCY", str(runtime_envelope()["case_concurrency"])
    )
    return environment


def rehearsal_case_concurrency(api_env: dict[str, str]) -> int:
    """Cases the local scorer overlaps on one harness.

    The scorer, not the harness, drives the overlap, so read it from the scorer
    environment: ``scorer_environment`` defaults it to the published envelope,
    and the harness environment carries it only when the caller exported it.
    """
    return int(api_env["DITTOBENCH_V8_CASE_CONCURRENCY"])


def runtime_envelope() -> dict[str, int]:
    """Memory cap, CPUs and case concurrency from the published envelope."""
    try:
        raw = json.loads(RUNTIME_ENVELOPE_PATH.read_text(encoding="utf-8"))
        return {
            "memory_limit_mib": int(raw["harness"]["memory_limit_mib"]),
            "cpus": int(raw["harness"]["cpus"]),
            "case_concurrency": int(raw["concurrency"]["case_concurrency"]),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return dict(_ENVELOPE_FALLBACK)


def process_group_rss_bytes(pgid: int) -> int:
    """Resident memory of every process in ``pgid`` (portable ``ps``)."""
    completed = subprocess.run(
        ["ps", "-A", "-o", "pgid=,rss="], capture_output=True, text=True, check=False
    )
    total_kib = 0
    for line in completed.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == str(pgid) and fields[1].isdigit():
            total_kib += int(fields[1])
    return total_kib * 1024


def store_bytes(tmp: Path) -> int:
    """The harness store size. Validators keep it in the /tmp tmpfs, whose pages
    count against the same memory cap as the process."""
    return sum(
        path.stat().st_size for path in tmp.glob("rehearsal.db*") if path.is_file()
    )


class HarnessMemoryWatch:
    """Sample the harness's resident memory plus its store against the cap.

    Practice runs the harness as a host process, so the kernel will not OOM-kill
    it at the validator cap. This reports the same number the validator's cgroup
    would charge and fails the rehearsal when it crosses the published cap, so
    an over-cap harness is found here rather than on a scored lease.
    """

    def __init__(self, pgid: int, tmp: Path, *, interval: float = 1.0) -> None:
        self.pgid = pgid
        self.tmp = tmp
        self.interval = interval
        self.peak_bytes = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def sample(self) -> None:
        used = process_group_rss_bytes(self.pgid) + store_bytes(self.tmp)
        self.peak_bytes = max(self.peak_bytes, used)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self.sample()

    def start(self) -> HarnessMemoryWatch:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def enforce_memory_envelope(peak_bytes: int, cap_mib: int) -> str:
    """Report peak usage against the cap; raise past it like a validator would."""
    peak_mib = peak_bytes / (1024 * 1024)
    line = (
        f"harness memory peak {peak_mib:.0f} MiB (RSS + store) of the "
        f"{cap_mib} MiB validator cap ({100 * peak_mib / cap_mib:.0f}%)"
    )
    if peak_mib >= cap_mib:
        raise RehearsalError(
            f"harness_oom (local): {line}. A validator kills this harness and "
            "charges the attempt; see docs/RUNTIME-ENVELOPE.md"
        )
    if peak_mib >= MEMORY_WARN_FRACTION * cap_mib:
        line += " -- WARNING: little headroom before a scored OOM"
    return line


def pin_harness_cpus(pid: int, cpus: int) -> str | None:
    """Pin the harness to the validator's CPU count where the OS allows it."""
    if not hasattr(os, "sched_setaffinity"):
        return (
            f"note: this OS cannot pin the harness to {cpus} CPUs; validators "
            f"give it {cpus}, so local latency is optimistic"
        )
    available = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(pid, set(available[:cpus]))
    return None


def longmem_judge_context() -> str:
    judge = judge_evaluator()
    return (
        f"{judge.FORK_REPOSITORY}"
        f"?ref={judge.FORK_REF}&checksum={judge.FORK_REVISION}"
    )


def verify_longmem_judge_evaluator() -> None:
    """Assert the evaluator inside the judge image is the recorded fork file.

    The build context is already content-pinned by ``checksum=``, so this does
    not guard the network. It guards this repository: if the recorded fork
    revision and the recorded evaluator digest ever disagree -- a constant
    bumped without the digest, or a digest bumped without the constant -- the
    rehearsal must stop rather than score 500 questions with an evaluator whose
    behaviour nobody reviewed.
    """
    judge = judge_evaluator()
    completed = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "sha256sum",
            longmem_judge_image(),
            judge.EVALUATOR_PATH,
        ],
        stdout=subprocess.PIPE,
        text=True,
        env=sanitized_build_env(),
        check=True,
    )
    fields = completed.stdout.split()
    observed = fields[0] if fields else ""
    if observed != judge.FORK_EVALUATOR_SHA256:
        raise RehearsalError(
            "judge image carries evaluator sha256 "
            f"{observed or '<unreadable>'}, expected "
            f"{judge.FORK_EVALUATOR_SHA256} for fork revision "
            f"{judge.FORK_REVISION}"
        )


def ensure_longmem_judge_image() -> None:
    judge = judge_evaluator()
    image = longmem_judge_image()
    inspected = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            '{{ index .Config.Labels "org.opencontainers.image.revision" }}',
            image,
        ],
        stdout=subprocess.PIPE,
        text=True,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if inspected.returncode != 0 or inspected.stdout.strip() != judge.FORK_REVISION:
        dockerfile = (LONGMEM_DIR / "Dockerfile.judge").read_bytes()
        print(
            "building the pinned LongMemEval judge image "
            f"(Ditto fork {judge.FORK_REVISION[:12]} of upstream "
            f"{judge.UPSTREAM_REVISION[:12]})...",
            flush=True,
        )
        subprocess.run(
            [
                "docker",
                "build",
                "--file",
                "-",
                "--label",
                f"org.opencontainers.image.revision={judge.FORK_REVISION}",
                "--label",
                f"ai.heyditto.longmemeval.upstream={judge.UPSTREAM_REVISION}",
                "--tag",
                image,
                longmem_judge_context(),
            ],
            input=dockerfile,
            env=sanitized_build_env(),
            check=True,
        )
    verify_longmem_judge_evaluator()


def start_process(
    command: list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    log_path: Path,
) -> tuple[subprocess.Popen[bytes], Any]:
    output = log_path.open("wb")
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception:
        output.close()
        raise
    return process, output


def summarize_longmem(
    evaluation_path: Path, *, limit: int | None, bench_version: int
) -> dict[str, Any]:
    rows = [
        json.loads(line)
        for line in evaluation_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    expected = 500 if limit is None else limit
    ids = [row.get("question_id") for row in rows]
    if (
        len(rows) != expected
        or len(set(ids)) != expected
        or not all(isinstance(value, str) and value for value in ids)
    ):
        raise RehearsalError(
            "LongMemEval judge returned "
            f"{len(rows)} unique rows; expected {expected}"
        )
    judge = judge_evaluator()
    labels: list[bool] = []
    abstention: list[bool] = []
    for row in rows:
        autoeval = row.get("autoeval_label")
        if (
            not isinstance(autoeval, dict)
            or autoeval.get("model") != judge.JUDGE_MODEL
        ):
            recorded = autoeval.get("model") if isinstance(autoeval, dict) else None
            raise RehearsalError(
                f"LongMemEval output was judged by {recorded!r}, not the pinned "
                f"judge {judge.JUDGE_MODEL!r}"
            )
        label = autoeval.get("label")
        if not isinstance(label, bool):
            raise RehearsalError("LongMemEval judge emitted a non-boolean label")
        labels.append(label)
        if str(row["question_id"]).endswith("_abs"):
            abstention.append(label)
    return {
        # 2: the judge is no longer the official gpt-4o, so
        # `official_full_condition` was renamed to `full_condition` and
        # `official_protocol` added. A 500-question run is still a full
        # condition; it is not an official-protocol LongMemEval score.
        "schema_version": 2,
        "condition": LONGMEM_CONDITION,
        "bench_version": bench_version,
        "dataset_sha256": LONGMEM_DATASET_SHA256,
        "dataset_revision": LONGMEM_DATASET_REVISION,
        "source_revision": judge.FORK_REVISION,
        "upstream_revision": judge.UPSTREAM_REVISION,
        "evaluator_sha256": judge.FORK_EVALUATOR_SHA256,
        "reader_model": "openai/gpt-4.1",
        "reader_profile": "longmemeval-openrouter-gpt41-reader-v1",
        "judge_model": judge.JUDGE_MODEL,
        "judge_profile": judge.JUDGE_PROFILE_REVISION,
        "judge_max_completion_tokens": judge.JUDGE_MAX_COMPLETION_TOKENS,
        "judge_route_provider": judge.JUDGE_ROUTE_PROVIDER,
        "official_protocol": judge.OFFICIAL_PROTOCOL,
        "n": len(labels),
        "correct": sum(labels),
        "accuracy": round(sum(labels) / len(labels), 6),
        "abstention_n": len(abstention),
        "abstention_correct": sum(abstention),
        "full_condition": limit is None and len(labels) == 500,
        "evaluation_sha256": sha256_file(evaluation_path),
    }


def longmem_adapter_command(
    *,
    args: argparse.Namespace,
    kit_dir: Path,
    dataset: Path,
    harness_urls: list[str],
    hypotheses: Path,
    manifest: Path,
    user_id_namespace: str,
) -> list[str]:
    command = [
        sys.executable,
        str(LONGMEM_DIR / "longmemeval_adapter.py"),
        "--dataset",
        str(dataset),
        "--dataset-sha256",
        LONGMEM_DATASET_SHA256,
        "--harness-urls",
        ",".join(harness_urls),
        "--output",
        str(hypotheses),
        "--manifest",
        str(manifest),
        "--agent-label",
        kit_dir.name,
        "--bench-version",
        str(args.bench_version),
        "--retrieval-mode",
        "native-memory-tools",
        "--answer-model",
        "openai/gpt-4.1",
        "--answer-model-profile",
        "longmemeval-openrouter-gpt41-reader-v1",
        "--user-id-namespace",
        user_id_namespace,
    ]
    if args.longmem_limit is not None:
        command.extend(("--limit", str(args.longmem_limit)))
    return command


def run_longmem(
    *,
    args: argparse.Namespace,
    kit_dir: Path,
    harness_binary: Path,
    tmp: Path,
) -> dict[str, Any]:
    require_command("docker")
    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise RehearsalError(
            "--longmem-eval requires OPENROUTER_API_KEY in the exported environment; "
            "the value remains only in the trusted local reader and judge proxies"
        )
    dataset = ensure_longmem_dataset()
    ensure_longmem_judge_image()
    reader_port, judge_port, *harness_ports = reserve_ports(2 + args.longmem_shards)
    reader_url = f"http://127.0.0.1:{reader_port}"
    judge_url = f"http://127.0.0.1:{judge_port}"
    processes: list[tuple[str, subprocess.Popen[bytes], Path, Any]] = []
    try:
        proxy_env = os.environ.copy()
        proxy_env["PORT"] = str(reader_port)
        reader_log = tmp / "longmem-reader.log"
        reader, reader_output = start_process(
            [sys.executable, str(LONGMEM_DIR / "openrouter_reader_proxy.py")],
            cwd=LONGMEM_DIR,
            environment=proxy_env,
            log_path=reader_log,
        )
        processes.append(("longmem reader", reader, reader_log, reader_output))
        wait_for_health(reader_url, reader)

        harness_urls: list[str] = []
        for shard, port in enumerate(harness_ports, 1):
            harness_env = os.environ.copy()
            harness_env.pop("OPENROUTER_API_KEY", None)
            harness_env["DITTOBENCH_PROVIDER"] = "chutes"
            harness_env["DITTOBENCH_MODEL"] = "openai/gpt-4.1"
            harness_env["DITTOBENCH_INFERENCE_BASE_URL"] = reader_url + "/v1"
            harness_env["CHUTES_BASE_URL"] = reader_url + "/v1"
            harness_env["CHUTES_API_KEY"] = "local-longmemeval-non-secret"
            harness_env["DITTOBENCH_DB"] = str(tmp / f"longmem-shard-{shard}.db")
            harness_log = tmp / f"longmem-harness-{shard}.log"
            harness, harness_output = start_process(
                [str(harness_binary), "serve", "--port", str(port)],
                cwd=kit_dir,
                environment=harness_env,
                log_path=harness_log,
            )
            processes.append(
                (f"longmem harness {shard}", harness, harness_log, harness_output)
            )
            harness_url = f"http://127.0.0.1:{port}"
            wait_for_health(harness_url, harness)
            harness_urls.append(harness_url)

        hypotheses = tmp / "longmemeval-hypotheses.jsonl"
        manifest = tmp / "longmemeval-manifest.json"
        adapter_command = longmem_adapter_command(
            args=args,
            kit_dir=kit_dir,
            dataset=dataset,
            harness_urls=harness_urls,
            hypotheses=hypotheses,
            manifest=manifest,
            user_id_namespace=secrets.token_hex(16),
        )
        print(
            f"running LongMemEval-S on {args.longmem_limit or 500} questions "
            f"across {args.longmem_shards} isolated stores...",
            flush=True,
        )
        subprocess.run(adapter_command, cwd=REPO_ROOT, check=True)

        judge_env = os.environ.copy()
        judge_env["PORT"] = str(judge_port)
        judge_log = tmp / "longmem-judge.log"
        judge, judge_output = start_process(
            [sys.executable, str(LONGMEM_DIR / "openrouter_judge_proxy.py")],
            cwd=LONGMEM_DIR,
            environment=judge_env,
            log_path=judge_log,
        )
        processes.append(("longmem judge", judge, judge_log, judge_output))
        wait_for_health(judge_url, judge)

        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--add-host",
                "host.docker.internal:host-gateway",
                "--env",
                "OPENAI_API_KEY=local-longmemeval-non-secret",
                "--env",
                f"OPENAI_BASE_URL=http://host.docker.internal:{judge_port}/v1",
                "--mount",
                f"type=bind,src={tmp},dst=/results",
                "--mount",
                f"type=bind,src={dataset},dst=/data/longmemeval_s_cleaned.json,readonly",
                longmem_judge_image(),
                judge_evaluator().JUDGE_SHORT_NAME,
                "/results/longmemeval-hypotheses.jsonl",
                "/data/longmemeval_s_cleaned.json",
            ],
            env=sanitized_build_env(),
            check=True,
        )
        evaluation = tmp / (
            "longmemeval-hypotheses.jsonl"
            + judge_evaluator().evaluation_suffix(
                judge_evaluator().JUDGE_SHORT_NAME
            )
        )
        result = summarize_longmem(
            evaluation,
            limit=args.longmem_limit,
            bench_version=args.bench_version,
        )
        result["hypotheses_sha256"] = sha256_file(hypotheses)
        result["manifest_sha256"] = sha256_file(manifest)
        return result
    except (subprocess.CalledProcessError, RehearsalError):
        for label, _, log_path, _ in processes:
            tail = log_tail(log_path)
            if tail:
                print(f"\n--- {label} log tail ---\n{tail}", file=sys.stderr)
        raise
    finally:
        for _, process, _, output in reversed(processes):
            stop_process(process)
            output.close()


def harness_rehearsal_env(tmp: Path, *, gates: bool) -> dict[str, str]:
    """Harness environment for the rehearsal: an isolated store, plus the
    completion log the v13 gate replay reads and the `answer` slot switch
    when `--gates` is on."""
    environment = os.environ.copy()
    # A canonical validator starts every submission with a fresh store. Keep
    # local rehearsals equally isolated from seed-user and previous runs.
    environment["DITTOBENCH_DB"] = str(tmp / "rehearsal.db")
    if gates:
        environment[COMPLETION_LOG_ENV] = str(tmp / "completions.jsonl")
        environment[ANSWER_SLOT_ENV] = "1"
    else:
        environment.pop(COMPLETION_LOG_ENV, None)
        environment.pop(ANSWER_SLOT_ENV, None)
    return environment


def scorer_advertised_bench_versions(api_url: str) -> list[int] | None:
    """The bench versions the local scorer build advertises (`/v1/capabilities`
    `supported_bench_versions`), or None when the build carries no release
    identity and cannot answer."""
    try:
        capabilities = request_json(f"{api_url}/v1/capabilities")
    except RehearsalError:
        return None
    versions = capabilities.get("supported_bench_versions")
    if not isinstance(versions, list):
        return None
    return sorted(int(v) for v in versions)


def require_scorer_bench_version(api_url: str, bench_version: int) -> None:
    """Fail loudly, before submitting, when the local scorer at this checkout
    does not advertise the requested contract. The kit ceiling
    (`MAX_BENCH_VERSION`) may lead the scorer while a contract is still landing;
    the scorer's `(supported: ...)` 400 on /v1/submit is the same fact stated
    less helpfully."""
    advertised = scorer_advertised_bench_versions(api_url)
    if advertised is None or bench_version in advertised:
        return
    raise RehearsalError(
        f"the local scorer build advertises bench versions {advertised}, not "
        f"{bench_version}; run --bench-version {max(advertised)} or check out a "
        "services/dittobench-api that advertises "
        f"{bench_version} (cmd/dittobench-api supportedBenchVersions)"
    )


def gate_artifact_paths(tmp: Path, run_id: str) -> dict[str, Path]:
    """Where the local scorer and harness left the pass-off artifacts."""
    return {
        "dataset": tmp / "artifacts" / f"{run_id}.json",
        "transcript": tmp / "artifacts" / f"{run_id}.transcript.json",
        "projection": tmp / "private-projections" / f"{run_id}.projection.json",
        "completions": tmp / "completions.jsonl",
    }


def replay_gates(tmp: Path, completed: dict[str, Any]) -> dict[str, Any]:
    """Replay the public v13 gates over a finished run's kept artifacts."""
    run_id = str(completed.get("run_id", ""))
    paths = gate_artifact_paths(tmp, run_id)
    for name in ("dataset", "transcript"):
        if not paths[name].is_file():
            raise RehearsalError(
                f"--gates needs the {name} artifact from the local scorer; "
                f"missing {paths[name]}"
            )
    completions = (
        rehearsal_gates.load_jsonl(paths["completions"])
        if paths["completions"].is_file()
        else []
    )
    projection = (
        rehearsal_gates.load_json(paths["projection"])
        if paths["projection"].is_file()
        else None
    )
    report = (
        completed.get("report") if isinstance(completed.get("report"), dict) else None
    )
    return rehearsal_gates.evaluate_run(
        rehearsal_gates.load_json(paths["dataset"]),
        rehearsal_gates.load_json(paths["transcript"]),
        completions,
        report,
        projection,
    )


def keep_gate_artifacts(
    destination: Path, tmp: Path, completed: dict[str, Any], gates: dict[str, Any]
) -> list[Path]:
    """Copy the pass-off artifacts and the gate result out of the temporary
    directory so `scripts/rehearsal_gates.py` can re-run offline. The private
    projection manifest is copied too: it is this run's own alias map, needed
    to join the harness log to the canonical case ids."""
    destination.mkdir(parents=True, exist_ok=True)
    run_id = str(completed.get("run_id", ""))
    kept: list[Path] = []
    for name, source in gate_artifact_paths(tmp, run_id).items():
        if not source.is_file():
            continue
        target = destination / f"{name}{source.suffix or '.json'}"
        shutil.copyfile(source, target)
        os.chmod(target, 0o600)
        kept.append(target)
    for name, payload in (("report.json", completed), ("gates.json", gates)):
        target = destination / name
        write_report(target, payload)
        kept.append(target)
    return kept


def run(args: argparse.Namespace) -> int:
    require_command("cargo")
    require_command("go")
    kit_dir = args.starter_kit.expanduser().resolve()
    if not (kit_dir / "Cargo.toml").is_file():
        raise RehearsalError(f"starter kit must contain Cargo.toml: {kit_dir}")
    if not API_DIR.is_dir():
        raise RehearsalError(
            "local rehearsal needs the ditto-subnet monorepo checkout; "
            f"missing {API_DIR}"
        )
    args.bench_version = resolve_bench_version(args.bench_version)
    print(f"rehearsing bench_version {args.bench_version}", flush=True)
    if uses_dueling_slice(args):
        # The slice is built for one seed (run_seed == seed), so pin it now.
        if args.seed is None:
            args.seed = secrets.randbelow(2**62) + 1
        elif args.seed <= 0:
            raise RehearsalError("a bench 16+ slice rehearsal needs a positive --seed")

    with tempfile.TemporaryDirectory(prefix="dittobench-local-rehearsal-") as raw_tmp:
        tmp = Path(raw_tmp)
        api_binary = tmp / "dittobench-api"
        harness_log = tmp / "harness.log"
        api_log = tmp / "api.log"
        harness_port, api_port, broker_port = reserve_ports(3)
        harness_url = f"http://127.0.0.1:{harness_port}"
        api_url = f"http://127.0.0.1:{api_port}"

        print("building the miner harness and local v9 scorer...", flush=True)
        subprocess.run(
            ["cargo", "build", "--locked", "--bin", "dittobench-miner"],
            cwd=kit_dir,
            env=sanitized_build_env(),
            check=True,
        )
        metadata = subprocess.run(
            ["cargo", "metadata", "--no-deps", "--format-version", "1"],
            cwd=kit_dir,
            env=sanitized_build_env(),
            check=True,
            capture_output=True,
            text=True,
        )
        target_dir = Path(json.loads(metadata.stdout)["target_directory"])
        harness_binary = target_dir / "debug" / "dittobench-miner"
        subprocess.run(
            ["go", "build", "-o", str(api_binary), "./cmd/dittobench-api"],
            cwd=API_DIR,
            env=sanitized_build_env(),
            check=True,
        )

        harness_env = harness_rehearsal_env(tmp, gates=args.gates)
        api_env = scorer_environment(tmp, broker_port)
        # Bench 16 prices inference: meter the harness's chat so the summary
        # can show the estimated cost and cost factor (rehearsal_cost.py).
        cost_meter = (
            None
            if args.no_cost_meter
            else rehearsal_cost.meter_for_environment(harness_env)
        )

        harness: subprocess.Popen[bytes] | None = None
        api: subprocess.Popen[bytes] | None = None
        with harness_log.open("wb") as harness_output, api_log.open("wb") as api_output:
            try:
                # Started inside the protected scope so the finally below
                # always stops it; the meter binds nothing before start().
                if cost_meter is not None:
                    harness_env = rehearsal_cost.route_harness_through(
                        cost_meter.start(), harness_env
                    )
                harness = subprocess.Popen(
                    [str(harness_binary), "serve", "--port", str(harness_port)],
                    cwd=kit_dir,
                    env=harness_env,
                    stdout=harness_output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                envelope = runtime_envelope()
                cpu_note = pin_harness_cpus(harness.pid, envelope["cpus"])
                if cpu_note:
                    print(cpu_note, flush=True)
                concurrency = rehearsal_case_concurrency(api_env)
                if concurrency < envelope["case_concurrency"]:
                    print(
                        f"warning: case concurrency {concurrency} is below the "
                        f"validators' {envelope['case_concurrency']}; peak memory "
                        "and shared-state bugs under overlap are not exercised",
                        flush=True,
                    )
                memory_watch = HarnessMemoryWatch(harness.pid, tmp).start()
                api = subprocess.Popen(
                    [str(api_binary), "-port", str(api_port)],
                    cwd=API_DIR,
                    env=api_env,
                    stdout=api_output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                print("waiting for the harness and scorer...", flush=True)
                wait_for_health(harness_url, harness)
                wait_for_health(api_url, api)
                require_scorer_bench_version(api_url, args.bench_version)

                slice_bytes = None
                if uses_dueling_slice(args):
                    print(
                        "building a local dueling slice from the public default "
                        f"generator (seed {args.seed})...",
                        flush=True,
                    )
                    slice_bytes = build_local_slice(
                        tmp,
                        run_seed=args.seed,
                        bench_version=args.bench_version,
                        sandbox=args.slice_sandbox,
                        timeout=args.timeout,
                    )
                accepted = request_json(
                    f"{api_url}/v1/submit",
                    method="POST",
                    payload=submit_body(
                        args.run_size,
                        harness_url,
                        args.seed,
                        args.bench_version,
                        slice_bytes,
                    ),
                )
                run_id = accepted.get("run_id")
                if not isinstance(run_id, str) or not run_id:
                    raise RehearsalError(f"submit response omitted run_id: {accepted}")
                print(
                    f"running v9 {args.run_size} profile (run {run_id})...",
                    flush=True,
                )
                completed = poll_run(api_url, run_id, timeout=args.timeout)
                memory_watch.stop()
                memory_watch.sample()
                print(
                    enforce_memory_envelope(
                        memory_watch.peak_bytes, envelope["memory_limit_mib"]
                    ),
                    flush=True,
                )
                if completed.get("status") != "done":
                    failure = completed.get("failure") or {}
                    detail = (
                        completed.get("error")
                        or failure.get("code")
                        or "unknown failure"
                    )
                    raise RehearsalError(f"local scorer failed run {run_id}: {detail}")
                print(format_summary(completed))
                dueling_summary = format_dueling_summary(completed.get("report") or {})
                if dueling_summary:
                    print(dueling_summary)
                combined = dict(completed)
                cost = rehearsal_cost.estimate(
                    cost_meter, completed.get("report") or {}, args.bench_version
                )
                combined["priced_cost_estimate"] = cost
                print(rehearsal_cost.format_estimate(cost, args.bench_version))
                if args.gates:
                    gates = replay_gates(tmp, completed)
                    combined["gates"] = gates
                    print(rehearsal_gates.format_gates(gates))
                    if args.keep_artifacts is not None:
                        kept = keep_gate_artifacts(
                            args.keep_artifacts.expanduser().resolve(),
                            tmp,
                            completed,
                            gates,
                        )
                        print(
                            f"kept {len(kept)} pass-off artifacts in {args.keep_artifacts}"
                        )
                report_path = (
                    args.report.expanduser().resolve()
                    if args.report is not None
                    else None
                )
                if report_path is not None:
                    # Preserve the completed Bench report even if the optional,
                    # separately scored research adapter later fails.
                    write_report(report_path, combined)
                if args.longmem_eval:
                    stop_process(api)
                    api = None
                    stop_process(harness)
                    harness = None
                    longmem = run_longmem(
                        args=args,
                        kit_dir=kit_dir,
                        harness_binary=harness_binary,
                        tmp=tmp,
                    )
                    combined["longmemeval"] = longmem
                    print(format_longmem_summary(longmem))
                    if report_path is not None:
                        write_report(report_path, combined)
                if report_path is not None:
                    print(f"wrote report: {report_path}")
                return 0
            except (subprocess.CalledProcessError, RehearsalError) as exc:
                print(f"local rehearsal failed: {exc}", file=sys.stderr)
                for label, path in (("harness", harness_log), ("scorer", api_log)):
                    tail = log_tail(path)
                    if tail:
                        print(f"\n--- {label} log tail ---\n{tail}", file=sys.stderr)
                return 1
            finally:
                stop_process(api)
                stop_process(harness)
                if cost_meter is not None:
                    cost_meter.stop()


def main() -> int:
    try:
        return run(parse_args())
    except (subprocess.CalledProcessError, RehearsalError) as exc:
        print(f"local rehearsal failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
