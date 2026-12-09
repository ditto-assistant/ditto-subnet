from __future__ import annotations

from pathlib import Path

from ditto.preview.composition import compose
from ditto.preview.urls import PROD_PLATFORM, plan_urls

DASHBOARD = Path(__file__).parents[3] / "apps/platform/dashboard"


def _local(profiles: list[str]) -> dict[str, str]:
    return plan_urls(
        compose(profiles), "id", control_url="http://127.0.0.1:4077", local=True
    )


def test_local_dashboard_proxies_to_the_plan_platform() -> None:
    assert _local(["dashboard"])["dashboard_proxy_target"] == PROD_PLATFORM
    assert _local(["stack"])["dashboard_proxy_target"] == "http://127.0.0.1:8000"
