"""Starlette middleware + FastAPI exception handlers."""

from __future__ import annotations

from ditto.api_server.middleware.error_envelope import register_exception_handlers
from ditto.api_server.middleware.public_cache import PublicCacheMiddleware
from ditto.api_server.middleware.public_rate_limit import PublicRateLimitMiddleware
from ditto.api_server.middleware.public_read_admission import (
    PublicReadAdmission,
    PublicReadAdmissionMiddleware,
    effective_public_read_limit,
)
from ditto.api_server.middleware.request_body_limit import RequestBodyLimitMiddleware
from ditto.api_server.middleware.request_id import (
    REQUEST_ID_HEADER,
    RequestIdFilter,
    RequestIDMiddleware,
    request_id_var,
)
from ditto.api_server.middleware.sized_gzip import SizedGZipMiddleware

__all__ = [
    "PublicCacheMiddleware",
    "PublicRateLimitMiddleware",
    "PublicReadAdmission",
    "PublicReadAdmissionMiddleware",
    "REQUEST_ID_HEADER",
    "RequestBodyLimitMiddleware",
    "RequestIdFilter",
    "RequestIDMiddleware",
    "SizedGZipMiddleware",
    "effective_public_read_limit",
    "register_exception_handlers",
    "request_id_var",
]
