"""RequestBodyLimitMiddleware: declared and streamed caps, route overrides."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import FastAPI, File, Request, UploadFile
from pydantic import BaseModel

from ditto.api_server import create_api_server
from ditto.api_server.middleware import (
    REQUEST_ID_HEADER,
    RequestBodyLimitMiddleware,
    RequestIDMiddleware,
    register_exception_handlers,
)
from ditto.api_server.middleware.error_envelope import ERROR_CODE_REQUEST_TOO_LARGE
from ditto.tests.api_server.conftest import make_api_server_config

_DEFAULT = 1024
_UPLOAD = 4096


class _Payload(BaseModel):
    text: str


def _build() -> FastAPI:
    app = FastAPI()
    app.state.calls = []

    @app.post("/api/v1/model")
    async def model(payload: _Payload, request: Request) -> dict:
        request.app.state.calls.append("model")
        return {"length": len(payload.text)}

    @app.post("/api/v1/raw")
    async def raw(request: Request) -> dict:
        request.app.state.calls.append("raw")
        return {"length": len(await request.body())}

    @app.post("/api/v1/upload/agent")
    async def upload(
        request: Request, agent_tar: Annotated[UploadFile, File()]
    ) -> dict:
        request.app.state.calls.append("upload")
        return {"length": len(await agent_tar.read())}

    register_exception_handlers(app)
    app.add_middleware(
        RequestBodyLimitMiddleware,
        default_max_bytes=_DEFAULT,
        route_max_bytes=[(r"/api/v1/upload/agent", _UPLOAD)],
    )
    app.add_middleware(RequestIDMiddleware)
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


async def _chunks(total: int, size: int = 256) -> AsyncIterator[bytes]:
    for start in range(0, total, size):
        yield b" " * min(size, total - start)


def _assert_refused(response: httpx.Response, limit: int) -> None:
    assert response.status_code == 413
    body = response.json()
    assert body["error_code"] == ERROR_CODE_REQUEST_TOO_LARGE
    assert body["message"] == f"request body exceeds {limit} bytes"
    assert body["request_id"] == response.headers[REQUEST_ID_HEADER]


class TestRequestBodyLimit:
    async def test_chunked_body_over_the_cap_fails_a_handler_reading_it(
        self,
    ) -> None:
        app = _build()
        async with _client(app) as client:
            response = await client.post("/api/v1/raw", content=_chunks(_DEFAULT + 1))
        _assert_refused(response, _DEFAULT)
        assert app.state.calls == ["raw"]


class TestFactoryWiring:
    async def test_oversized_heartbeat_is_refused_before_auth(self) -> None:
        app = create_api_server(make_api_server_config())
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            response = await c.post(
                "/api/v1/validator/heartbeat", content=_chunks(16 * 1024 + 1)
            )
        _assert_refused(response, 16 * 1024)
