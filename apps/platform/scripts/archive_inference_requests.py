#!/usr/bin/env python3
"""Operator CLI for resumable S3 archival and pruning of inference_requests.

Every mode is a dry run until ``--apply`` is given.

- default: archive settled rows of expired grants (never deletes);
- ``--prune``: delete batches an earlier run archived, once they are at least
  ``--prune-lag-hours`` old, after downloading and verifying them again;
- ``--verify-manifest <key>``: check one archived batch, without Postgres.

Runbook: ``docs/inference-request-archive.md``.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from ditto.api_server.hippius import (
    DEFAULT_ENDPOINT,
    DEFAULT_REGION,
    HippiusClient,
    HippiusConfig,
    ensure_https,
)
from ditto.db.factory import create_db_engine
from ditto.db.inference_archive import (
    ArchivePolicy,
    ArchiveState,
    HippiusArchiveStorage,
    run_archive,
    run_prune,
    verify_remote_manifest,
)


def _archive_storage_config() -> HippiusConfig:
    bucket = os.environ.get("INFERENCE_ARCHIVE_BUCKET", "").strip()
    access_key = os.environ.get("INFERENCE_ARCHIVE_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("INFERENCE_ARCHIVE_SECRET_ACCESS_KEY", "").strip()
    endpoint = (
        os.environ.get("INFERENCE_ARCHIVE_ENDPOINT", DEFAULT_ENDPOINT).strip()
        or DEFAULT_ENDPOINT
    )
    region = (
        os.environ.get("INFERENCE_ARCHIVE_REGION", DEFAULT_REGION).strip()
        or DEFAULT_REGION
    )
    if not bucket or not access_key or not secret_key:
        raise SystemExit(
            "ERROR: INFERENCE_ARCHIVE_BUCKET, INFERENCE_ARCHIVE_ACCESS_KEY_ID, "
            "and INFERENCE_ARCHIVE_SECRET_ACCESS_KEY are required for S3 operations"
        )
    return HippiusConfig(
        endpoint_url=ensure_https(endpoint),
        bucket=bucket,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    defaults = ArchivePolicy()
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--retention-days", type=int, default=defaults.retention_days)
    parser.add_argument("--batch-size", type=int, default=defaults.batch_size)
    parser.add_argument("--max-batches", type=int, default=20)
    parser.add_argument("--sleep-ms", type=int, default=defaults.sleep_ms)
    parser.add_argument("--prune-lag-hours", type=int, default=defaults.prune_lag_hours)
    parser.add_argument("--prefix", default=defaults.prefix)
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="Directory for the cursor and batch log. Keep it between runs.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Upload (or, with --prune, delete). The default is a dry run.",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Prune batches archived by an earlier run instead of archiving.",
    )
    parser.add_argument(
        "--verify-manifest",
        default=None,
        help="Verify one archived manifest key in S3 without querying Postgres.",
    )
    args = parser.parse_args(argv)
    if args.verify_manifest is not None and (args.apply or args.prune):
        parser.error("--verify-manifest cannot be combined with --apply or --prune")
    if (args.apply or args.prune) and args.state_dir is None:
        parser.error("--apply and --prune require --state-dir")
    return args


def _jsonable(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else str(value)


async def _main() -> None:
    args = _parse_args()
    if args.verify_manifest is not None:
        async with HippiusClient(_archive_storage_config()) as client:
            manifest = await verify_remote_manifest(
                HippiusArchiveStorage(client), manifest_key=args.verify_manifest
            )
        print(
            json.dumps(
                {
                    "verified": True,
                    "batch_id": manifest.batch_id,
                    "row_count": manifest.row_count,
                    "gzip_bytes": manifest.gzip_bytes,
                    "object_key": manifest.object_key,
                },
                sort_keys=True,
            )
        )
        return

    policy = ArchivePolicy(
        retention_days=args.retention_days,
        batch_size=args.batch_size,
        max_batches=args.max_batches,
        prune_lag_hours=args.prune_lag_hours,
        sleep_ms=args.sleep_ms,
        prefix=args.prefix,
    )
    state = ArchiveState(args.state_dir) if args.state_dir is not None else None
    engine = create_db_engine()
    try:
        report: Any
        if args.prune or args.apply:
            assert state is not None
            async with HippiusClient(_archive_storage_config()) as client:
                run = run_prune if args.prune else run_archive
                report = await run(
                    engine,
                    storage=HippiusArchiveStorage(client),
                    policy=policy,
                    state=state,
                    apply=args.apply,
                )
        else:
            report = await run_archive(engine, storage=None, policy=policy, state=state)
    finally:
        await engine.dispose()
    print(json.dumps(dataclasses.asdict(report), default=_jsonable, sort_keys=True))


if __name__ == "__main__":
    asyncio.run(_main())
