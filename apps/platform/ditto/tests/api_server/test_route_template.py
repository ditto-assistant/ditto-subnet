"""Tests for matched_route_template with included routers and root_path."""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request
from httpx import ASGITransport, AsyncClient

from ditto.api_server.route_template import matched_route_template


async def test_matched_route_template_handles_root_path_prefix() -> None:
    app = FastAPI()
    router = APIRouter(prefix="/admin")

    @router.get("/items/{item_id}")
    async def get_item(item_id: str, request: Request) -> dict[str, str]:
        return {"template": matched_route_template(request), "item_id": item_id}

    app.include_router(router, prefix="/api/v1")

    transport = ASGITransport(app=app, root_path="/mounted")
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/mounted/api/v1/admin/items/42")

    assert response.status_code == 200
    assert response.json() == {
        "template": "/api/v1/admin/items/{item_id}",
        "item_id": "42",
    }
