#!/usr/bin/env python3
"""Prove that a recent, complete Platform backup exists, without decrypting it.

Runs on a GitHub runner with the read-only backup key, never on the database
host. The run log is public, so it says only whether the check passed.
"""

import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

# The restore drill owns manifest validation, including the 36-hour age limit.
spec = importlib.util.spec_from_file_location(
    "drill", Path(__file__).resolve().parents[1] / "platform-pg-restore-drill.py"
)
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)
backup = drill.backup

COMPLETE = {"ditto_platform_prod", "globals", "manifest"}
# The backup service is killed after 90 minutes. Until then a newer group without
# its manifest is an upload in progress, not a broken backup.
IN_PROGRESS = timedelta(hours=2)
ATTEMPTS = 3


def check(s3, now):
    """Raise unless the newest backup is complete, intact in size, and recent."""
    groups = {}
    for item in s3.list("daily/"):
        parsed = backup.parse_key(item["key"])
        if parsed and parsed[0] == "daily":
            groups.setdefault(parsed[1], {})[parsed[2]] = item
    settled = [
        instant
        for instant, objects in groups.items()
        if set(objects) == COMPLETE or now - instant > IN_PROGRESS
    ]
    if not settled:
        raise RuntimeError("no backup")
    newest = max(settled)
    objects = groups[newest]
    if set(objects) != COMPLETE:
        raise RuntimeError("newest backup is incomplete")
    with tempfile.TemporaryDirectory() as scratch:
        file = Path(scratch) / "manifest.json"
        s3.download(objects["manifest"]["key"], file, max_bytes=65536)
        manifest = json.loads(file.read_text())
    drill.validate_manifest(manifest, newest.strftime("%Y%m%dT%H%M%SZ"), now)
    sizes = {
        item["key"].rsplit("/", 1)[1]: item["size"]
        for kind, item in objects.items()
        if kind != "manifest"
    }
    if sizes != {item["name"]: item["size"] for item in manifest["objects"]}:
        raise RuntimeError("stored backup differs from its manifest")


def main(directory, *, connect=backup.S3, pause=time.sleep):
    for attempt in range(1, ATTEMPTS + 1):
        try:
            check(connect(directory), datetime.now(UTC))
        except Exception:
            # Provider errors can carry presigned URLs. Say nothing about why.
            if attempt < ATTEMPTS:
                pause(30)
        else:
            print("Platform PostgreSQL backup check passed")
            return 0
    print(
        "Platform PostgreSQL backup check FAILED; private details withheld",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main(Path(os.environ["PG_RESTORE_DIRECTORY"])))
