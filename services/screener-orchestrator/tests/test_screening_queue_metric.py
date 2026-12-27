"""Fail-closed queue metric reads for the independent GCE autoscaler."""

from pathlib import Path
from typing import Any


def _publisher() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[3]
    template = (
        root
        / "infra/ansible/roles/screening_queue_metric/templates"
        / "publish-screening-queue-depth.py.j2"
    )
    source = template.read_text()
    for placeholder, value in (
        ("{{ screening_queue_metric_api_port }}", "8000"),
        ("{{ screening_queue_metric_env }}", "prod"),
        ("{{ screening_queue_metric_type }}", "custom.googleapis.com/test"),
    ):
        source = source.replace(placeholder, value)
    publisher: dict[str, Any] = {"__name__": "metric_publisher"}
    exec(compile(source, str(template), "exec"), publisher)
    return publisher
