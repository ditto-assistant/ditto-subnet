"""Pinned signing formats and fail-fast OAuth configuration constraints."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi import HTTPException

from ditto.api_server.config import (
    ApiServerConfigError,
    check_github_link_config,
    parse_github_link_config_from_env,
)
from ditto.api_server.contributor_identity import admin_actor
from ditto.api_server.github_link import GithubLinkConfig


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost.evil.example/api/v1/miner-auth/github/callback",
        "http://example.com/api/v1/miner-auth/github/callback",
        "https://user:password@example.com/api/v1/miner-auth/github/callback",
        "https://example.com/api/v1/miner-auth/github/callback?state=controlled",
        "https://example.com/api/v1/miner-auth/github/callback#fragment",
        "https://example.com/wrong-callback",
        "https://example.com:abc/api/v1/miner-auth/github/callback",
        "https://example.com:65536/api/v1/miner-auth/github/callback",
        "http://localhost:-1/api/v1/miner-auth/github/callback",
        # A left-to-right mark parses as a hostname but cannot be IDNA-encoded.
        "https://example\u200e.com/api/v1/miner-auth/github/callback",
    ],
)
def test_oauth_config_rejects_unsafe_redirects(url):
    with pytest.raises(ApiServerConfigError):
        check_github_link_config(
            GithubLinkConfig(
                enabled=True,
                client_id="fixture",
                client_secret="secret",
                redirect_url=url,
            )
        )


@pytest.mark.parametrize(("raw", "expected"), [("", 10.0), ("  ", 10.0), ("2.5", 2.5)])
def test_oauth_timeout_treats_empty_as_default(monkeypatch, raw, expected):
    monkeypatch.setenv("GITHUB_LINK_ENABLED", "true")
    monkeypatch.setenv("GITHUB_LINK_TIMEOUT_SECONDS", raw)
    assert parse_github_link_config_from_env().timeout_seconds == expected
    monkeypatch.setenv("GITHUB_LINK_TIMEOUT_SECONDS", "soon")
    with pytest.raises(ApiServerConfigError, match="must be numeric"):
        parse_github_link_config_from_env()
    # A disabled feature's unused timeout never blocks startup.
    monkeypatch.delenv("GITHUB_LINK_ENABLED")
    assert parse_github_link_config_from_env().timeout_seconds == 10.0


def test_oauth_defaults_off_and_requires_secret_when_enabled(monkeypatch):
    for name in (
        "GITHUB_LINK_ENABLED",
        "GITHUB_LINK_CLIENT_ID",
        "GITHUB_LINK_CLIENT_SECRET",
        "GITHUB_LINK_REDIRECT_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    config = parse_github_link_config_from_env()
    assert config.enabled is False
    check_github_link_config(config)
    with pytest.raises(ApiServerConfigError):
        check_github_link_config(replace(config, enabled=True))
    check_github_link_config(
        GithubLinkConfig(
            enabled=True,
            client_id="fixture",
            client_secret="secret",
            redirect_url="http://localhost/api/v1/miner-auth/github/callback",
        )
    )


@pytest.mark.parametrize(
    "header,detail",
    [
        (None, "X-Admin-Actor is required"),
        ("   ", "X-Admin-Actor is required"),
        ("a" * 121, "X-Admin-Actor must be at most 120 printable characters"),
        ("op\terator", "X-Admin-Actor must be at most 120 printable characters"),
    ],
)
def test_admin_actor_names_a_missing_or_invalid_header(header, detail):
    with pytest.raises(HTTPException) as rejected:
        admin_actor(header)
    assert (rejected.value.status_code, rejected.value.detail) == (422, detail)
    assert admin_actor("  operator@example.com ") == "operator@example.com"
