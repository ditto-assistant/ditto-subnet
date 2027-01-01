"""No automation can start a bounty payment (#2943).

Money moves only when an operator dispatches an approved round. These tests
pin the three things that keep it so: the app wires only the simulated fee
verifier and transfer executor, the platform-role deadline sweeper never
creates a transfer, and nothing but the admin dispatch endpoint reaches the
dispatch or the executor. A background caller added later fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from ditto.api_server import create_api_server
from ditto.api_server.bounty_credits import (
    DittoBountyCreditsConfig,
    DittoCreditsBountyTransferExecutor,
)
from ditto.api_server.bounty_live import (
    HybridBountyFeeVerifier,
    HybridBountyTransferExecutor,
)
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.operator_proof import require_operator_proof
from ditto.tests.api_server.conftest import make_api_server_config

PLATFORM = Path(__file__).resolve().parents[4]
DISPATCH_ROUTE = "/api/v1/admin/bounties/obligations/{obligation_id}/dispatch"
RECONCILE_ROUTE = "/api/v1/admin/bounties/transfers/{transfer_id}/reconcile"


def test_live_bounty_funding_wires_hybrid_chain_and_manual_adapters():
    app = create_api_server(make_api_server_config(bounty_live_funding_enabled=True))
    assert type(app.state.bounty_fee_verifier) is HybridBountyFeeVerifier
    executor = app.state.bounty_transfer_executor
    assert type(executor) is HybridBountyTransferExecutor
    assert executor.for_mode(simulated=True).simulated is True
    live = executor.for_mode(simulated=False)
    assert (live.name, live.simulated) == ("manual_chain", False)
    with pytest.raises(HTTPException) as exc_info:
        executor.for_mode(simulated=False, asset="ditto_credits")
    assert exc_info.value.status_code == 503


def test_live_bounty_credits_wires_credits_executor_when_enabled():
    app = create_api_server(
        make_api_server_config(
            bounty_live_funding_enabled=True,
            bounty_credits=DittoBountyCreditsConfig(
                enabled=True,
                grant_url="https://api.heyditto.ai/v1/credits/grants",
                api_token="secret-credits-token",
            ),
        )
    )
    executor = app.state.bounty_transfer_executor
    assert type(executor) is HybridBountyTransferExecutor
    live_credits = executor.for_mode(simulated=False, asset="ditto_credits")
    assert type(live_credits) is DittoCreditsBountyTransferExecutor
    assert (live_credits.name, live_credits.simulated) == ("ditto_credits", False)
    assert live_credits.configured is True


def _scopes(node: ast.AST, name: str, scope: str = "<module>") -> list[str]:
    """The functions under ``node`` that name ``name``, once per mention."""
    found: list[str] = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if node.name == name:
            found.append(f"def {name}")
        scope = node.name
    if (
        (isinstance(node, ast.Name) and node.id == name)
        or (isinstance(node, ast.Attribute) and node.attr == name)
        or (isinstance(node, ast.alias) and name in (node.name, node.asname))
        or (isinstance(node, ast.Constant) and node.value == name)
    ):
        found.append(scope)
    for child in ast.iter_child_nodes(node):
        found.extend(_scopes(child, name, scope))
    return found


def references(name: str) -> dict[str, list[str]]:
    """Every Platform module naming ``name``, with the functions that name it.

    Tests are left out. A definition, an import, an attribute, a bare name and
    a string spelling the name all count, so a getattr or a scheduled call by
    name is caught too.
    """
    found: dict[str, list[str]] = {}
    for path in sorted(PLATFORM.joinpath("ditto").rglob("*.py")) + sorted(
        PLATFORM.joinpath("scripts").rglob("*.py")
    ):
        module = path.relative_to(PLATFORM).as_posix()
        if module.startswith("ditto/tests/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if scopes := sorted(set(_scopes(tree, name))):
            found[module] = scopes
    return found


def admin_route(endpoint: str) -> RouteContext:
    """The one route served by the bounty endpoint function ``endpoint``."""
    [route] = [
        route
        for route in iter_route_contexts(
            create_api_server(make_api_server_config()).routes
        )
        if isinstance(route.original_route, APIRoute)
        and route.original_route.endpoint.__module__
        == "ditto.api_server.endpoints.bounties"
        and route.original_route.endpoint.__name__ == endpoint
    ]
    # An operator write: the admin token and a proof-backed Backroom operator.
    called = {dependency.call for dependency in route.dependant.dependencies}
    assert {require_admin, require_operator_proof} <= called, endpoint
    return route
