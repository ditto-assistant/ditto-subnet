#!/usr/bin/env python3
"""Operator CLI for resumable S3 archival and bounded pruning of inference_requests.

Defaults to ``--dry-run``. Pass ``--apply`` to upload and read-back verify
gzipped JSONL batches to S3/Hippius, and add ``--prune`` to delete verified
settled rows in bounded batches. Use ``--verify-manifest <key>`` to rehearse
integrity verification against an archived batch without touching Postgres.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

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
    HippiusArchiveStorage,
    run_archive,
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


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=5_000)
    parser.add_argument("--max-batches", type=int, default=20)
    parser.add_argument("--sleep-ms", type=int, default=100)
    parser.add_argument("--prefix", default="inference-requests-archive")
    parser.add_argument("--cursor-file", type=Path, default=None)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Upload and verify batches in S3 (default is dry-run).",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Delete verified archived rows from Postgres (requires --apply).",
    )
    parser.add_argument(
        "--verify-manifest",
        default=None,
        help="Verify one archived manifest key in S3 without querying Postgres.",
    )
    args = parser.parse_args()
    if args.prune and not args.apply:
        parser.error("--prune requires --apply")
    return args


async def _main() -> None:
    args = _parse_args()
    if args.verify_manifest:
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
        sleep_ms=args.sleep_ms,
        prefix=args.prefix,
    )
    engine = create_db_engine()
    try:
        if args.apply:
            async with HippiusClient(_archive_storage_config()) as client:
                report = await run_archive(
                    engine,
                    storage=HippiusArchiveStorage(client),
                    policy=policy,
                    cursor_file=args.cursor_file,
                    apply=True,
                    prune=args.prune,
                )
        else:
            report = await run_archive(
                engine,
                storage=None,
                policy=policy,
                cursor_file=args.cursor_file,
                apply=False,
                prune=args.prune,
            )
    finally:
        await engine.dispose()

    print(
        json.dumps(
            {
                "cutoff": report.cutoff.isoformat(),
                "dry_run": report.dry_run,
                "prune": report.prune,
                "batches_processed": report.batches_processed,
                "rows_scanned": report.rows_scanned,
                "rows_archived": report.rows_archived,
                "rows_verified": report.rows_verified,
                "rows_pruned": report.rows_pruned,
                "last_cursor": (
                    report.last_cursor.to_dict() if report.last_cursor else None
                ),
                "manifest_keys": list(report.manifest_keys),
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    asyncio.run(_main())
