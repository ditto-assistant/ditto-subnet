"""Every shipped screener unit leaves an idle-exited worker down."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
UNITS = (
    ROOT / "workers/screener/deploy/ditto-screener.service",
    ROOT / "infra/ansible/roles/screener_worker/templates/ditto-screener.service.j2",
    ROOT
    / "infra/ansible/roles/hetzner_screener_fleet/templates"
    / "ditto-screener-worker@.service.j2",
)
