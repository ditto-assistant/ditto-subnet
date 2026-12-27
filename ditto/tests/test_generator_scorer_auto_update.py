"""Exercise the real updater with a fake registry and service manager."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REVISION = "a" * 40
OLD = "b" * 40
DIGEST = "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "c" * 64
