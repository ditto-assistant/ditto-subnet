"""Contract tests for the shadow generator competition lane.

Covers the operator settings board, signed source uploads (archive checks,
duplicate trees, supersession), the trusted scorer's qualification loop (fresh
secret seeds, generator failures, nondeterminism, behavioral copies on the
probe seed, expired leases), the validator ledger, and the operator actions.
Rounds, where qualified generators are scored against agents, are covered by
``test_generator_rounds.py``; archive inspection by
``ditto/tests/test_generator_archive.py``.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import tarfile
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.generator import (
    MAX_CASES_PER_SEED,
    PROBE_ROTATION_CONFIRMATION,
    REINSTATE_SUBMISSION_CONFIRMATION,
    REJECT_SUBMISSION_CONFIRMATION,
    GeneratorCompetitionSettings,
    generator_settings_confirmation,
    source_signature_payload,
)
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.chain.models import NeuronInfo
from ditto.db.models import (
    ArtifactFetchAudit,
    GeneratorOperatorAction,
    GeneratorProbeEpoch,
    GeneratorRun,
    GeneratorSubmission,
    MinerAvatar,
)
from ditto.db.queries.generator import restored_reason
from ditto.tests.api_server.conftest import answer_registration_from_neurons
from ditto.tests.api_server.endpoints.test_scoring import (
    _install_chain,
    _ledger_headers,
)

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_SCORER_TOKEN = "test-generator-scorer-token-32-characters"
_ADMIN = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_SCORER = {"Authorization": f"Bearer {_SCORER_TOKEN}"}
_MINER = bittensor.Keypair.create_from_uri("//Bob")
_OTHER_MINER = bittensor.Keypair.create_from_uri("//Charlie")
_MINER_COLDKEY = "5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXXXX"
_SETTINGS_URL = "/api/v1/admin/generator-competition/settings"


def _settings(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "mode": "shadow",
        "panel_size": 4,
        "min_panel": 3,
        "min_solver_owners": 2,
        "solve_threshold": 0.5,
        "champion_bonus": 0.5,
        "seeds_per_run": 2,
        "cases_per_seed": 8,
        "window_days": 7,
        "copy_overlap_threshold": 0.5,
        "upload_cooldown_seconds": 60,
        "lease_ttl_seconds": 600,
        "max_attempts": 2,
        "retry_backoff_seconds": 60,
        "epochs_per_round": 4,
        "counted_columns": 5,
        "challenger_columns": 1,
        "reference_agent_ids": [],
        "privacy_window_rounds": 6,
        "onchain_commitment": False,
        "validator_rounds_enabled": False,
        "min_round_validators": 3,
        "upload_fee_required": False,
        "dueling_enabled": False,
        "rounds_per_season": 1,
        "dueling_shadow_bench_version": None,
        "skip_unchanged_rounds": True,
        "season_catchup_enabled": True,
        "season_catchup_max_agents": 5,
        "season_catchup_budget_usd": 10.0,
        "season_catchup_run_cost_usd": 0.5,
        "frontier_weight": 1.0,
        "frontier_oracle_agent_id": None,
        "frontier_audit_cases": 3,
        "frontier_audit_grace_hours": 24,
        "frontier_oracle_timeout_hours": 12,
        "frontier_oracle_model": None,
        "frontier_escalation_agent_id": None,
        "frontier_escalation_solve_threshold": 1.0,
        "frontier_escalation_max_cases": 8,
        "frontier_escalation_max_cases_per_column": 4,
        "frontier_escalation_max_failed_fraction": 0.25,
        "prescreen_enabled": False,
        "prescreen_cases": 16,
        "prescreen_panel_size": 3,
        "prescreen_columns": 4,
        "unreleased_copy_mode": "off",
        "unreleased_copy_threshold": 40.0,
        "one_paid_entry_per_operator": False,
    }
    base.update(overrides)
    return base


def _install(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    *,
    registered: tuple[bittensor.Keypair, ...] = (_MINER, _OTHER_MINER),
) -> None:
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        generator_scorer_token=_SCORER_TOKEN,
    )
    app.state.session_maker = maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    async def _chain() -> MagicMock:
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[
                NeuronInfo(
                    hotkey=key.ss58_address,
                    coldkey=f"{_MINER_COLDKEY[:-2]}{index:02d}",
                    uid=index,
                    stake=0.0,
                    validator_permit=False,
                )
                for index, key in enumerate(registered)
            ]
        )
        answer_registration_from_neurons(chain)
        return chain

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_chain_client] = _chain


async def _open_lane(client: httpx.AsyncClient, **overrides: Any) -> None:
    current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
    settings = _settings(**overrides)
    resp = await client.post(
        _SETTINGS_URL,
        headers=_ADMIN,
        json={
            "expected_revision": current["effective"]["revision"],
            "settings": settings,
            "reason": "open the shadow generator lane",
            "actor": "backroom:test",
            "confirmation": generator_settings_confirmation(settings["mode"]),
        },
    )
    assert resp.status_code == 200, resp.text


def _archive(salt: str = "", *, files: dict[str, bytes] | None = None) -> bytes:
    tree = files or {
        "go.mod": b"module example.com/gen\n\ngo 1.23\n",
        "main.go": f"package main\n\n// {salt}\nfunc main() {{}}\n".encode(),
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in sorted(tree):
            info = tarfile.TarInfo(name)
            info.size = len(tree[name])
            tar.addfile(info, io.BytesIO(tree[name]))
    return gzip.compress(buf.getvalue(), mtime=0)


def _upload_body(
    key: bittensor.Keypair, raw: bytes, *, sha: str | None = None
) -> dict[str, Any]:
    digest = sha or hashlib.sha256(raw).hexdigest()
    nonce = uuid4()
    ts = int(time.time())
    signature = key.sign(
        source_signature_payload(
            hotkey=key.ss58_address, source_sha256=digest, timestamp=ts, nonce=nonce
        )
    ).hex()
    return {
        "hotkey": key.ss58_address,
        "source_sha256": digest,
        "source_base64": base64.b64encode(raw).decode(),
        "signature": signature,
        "signature_timestamp": ts,
        "signature_nonce": str(nonce),
    }


def _refs(tag: str, count: int = 8) -> list[dict[str, str]]:
    """Case refs a generator would emit: fingerprints derived from ``tag``."""
    return [
        {
            "case_id": f"c{i}",
            "fingerprint": hashlib.sha256(f"{tag}:{i}".encode()).hexdigest(),
        }
        for i in range(count)
    ]


def _seed_output(seed: str, refs: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
    return {
        "seed": seed,
        "pack_sha256": hashlib.sha256(seed.encode()).hexdigest(),
        "validation": {"valid": True, "case_count": len(refs), "cases": refs},
        "duration_ms": 12,
        **extra,
    }


def _result(
    work: dict[str, Any],
    *,
    tag: str,
    probe_tag: str | None = None,
    deterministic: bool | None = True,
    build_ok: bool = True,
    seed_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    seeds = []
    if build_ok:
        for index, seed in enumerate(work["seeds"]):
            refs = _refs(f"{tag}:{index}", work["cases_per_seed"])
            out = _seed_output(seed, refs)
            if index == 0 and seed_overrides:
                out.update(seed_overrides)
            seeds.append(out)
    probe = (
        _seed_output(work["probe_seed"], _refs(f"probe:{probe_tag or tag}"))
        if build_ok
        else None
    )
    return {
        "lease_id": work["lease_id"],
        "run_id": work["run_id"],
        "submission_id": work["submission_id"],
        "source_sha256": work["source_sha256"],
        "scorer_version": "challenge-scorer/3",
        "sandbox": "docker",
        "build": {"ok": build_ok, "error": None if build_ok else "compile_failed: x"},
        "deterministic": deterministic if build_ok else None,
        "seeds": seeds,
        "probe": probe,
    }


async def _upload(client: httpx.AsyncClient, raw: bytes, key=_MINER) -> dict:
    resp = await client.post(
        "/api/v1/generator/submissions", json=_upload_body(key, raw)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _lease(client: httpx.AsyncClient) -> dict:
    resp = await client.get("/api/v1/generator-scorer/work", headers=_SCORER)
    assert resp.status_code == 200, resp.text
    return resp.json()["work"]


async def _post(client: httpx.AsyncClient, result: dict[str, Any]) -> httpx.Response:
    return await client.post(
        "/api/v1/generator-scorer/results", headers=_SCORER, json=result
    )


async def _make_due(
    maker: async_sessionmaker[AsyncSession], submission_id: str
) -> None:
    async with maker() as session:
        row = await session.get(GeneratorSubmission, UUID(submission_id))
        assert row is not None
        row.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()


async def _skip_cooldown(maker: async_sessionmaker[AsyncSession]) -> None:
    async with maker() as session:
        for row in await session.scalars(select(GeneratorSubmission)):
            row.submitted_at = row.submitted_at - timedelta(hours=2)
        await session.commit()


def test_signature_payload_is_the_pinned_wire_format() -> None:
    """Pinned literally here and in the miner CLI's ``test_generator``."""
    nonce = UUID("4b0d7e8e-5f3c-4c4e-9a8b-1e2f3a4b5c6d")
    payload = source_signature_payload(
        hotkey=_MINER.ss58_address,
        source_sha256="ab" * 32,
        timestamp=1_700_000_000,
        nonce=nonce,
    )
    expected = f"ditto-generator-v1:{_MINER.ss58_address}:{'ab' * 32}"
    assert payload == f"{expected}:1700000000:{nonce}".encode()


def test_cases_per_seed_reaches_the_pack_contract_cap() -> None:
    """``cases_per_seed`` may be set to the Go pack contract's ``MaxCases``
    (80, enough for ~350 cases over five counted columns) and no higher."""
    assert MAX_CASES_PER_SEED == 80
    settings = GeneratorCompetitionSettings.model_validate(_settings(cases_per_seed=80))
    assert settings.score_params()["target_cases"] == 80
    GeneratorCompetitionSettings.model_validate(_settings(cases_per_seed=70))
    for bad in (7, 81):
        with pytest.raises(ValidationError):
            GeneratorCompetitionSettings.model_validate(_settings(cases_per_seed=bad))


def test_challenger_columns_fill_the_round_column_capacity() -> None:
    """Challengers are bounded by the round's eight columns, not a fixed two:
    five counted columns leave room for three challengers and no more."""
    settings = GeneratorCompetitionSettings.model_validate(
        _settings(counted_columns=5, challenger_columns=3)
    )
    assert settings.counted_columns + settings.challenger_columns == 8
    GeneratorCompetitionSettings.model_validate(
        _settings(counted_columns=1, challenger_columns=7)
    )
    with pytest.raises(ValidationError, match="at most 8 columns"):
        GeneratorCompetitionSettings.model_validate(
            _settings(counted_columns=5, challenger_columns=4)
        )
    for bad in (-1, 8):
        with pytest.raises(ValidationError):
            GeneratorCompetitionSettings.model_validate(
                _settings(counted_columns=1, challenger_columns=bad)
            )


class TestSettings:
    async def test_lane_ships_closed_and_writes_are_guarded(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        assert (await client.get(_SETTINGS_URL)).status_code == 401
        board = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
        assert board["effective"]["settings"]["mode"] == "off"
        assert board["effective"]["source"] == "default"

        body = {
            "expected_revision": 0,
            "settings": _settings(),
            "reason": "open the shadow generator lane",
            "confirmation": "yes",
        }
        assert (
            await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        ).status_code == 409
        partial = {**body, "settings": {"mode": "shadow"}}
        partial["confirmation"] = generator_settings_confirmation("shadow")
        assert (
            await client.post(_SETTINGS_URL, headers=_ADMIN, json=partial)
        ).status_code == 422
        body["confirmation"] = generator_settings_confirmation("shadow")
        stale = {**body, "expected_revision": 3}
        assert (
            await client.post(_SETTINGS_URL, headers=_ADMIN, json=stale)
        ).status_code == 409
        ok = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert ok.status_code == 200 and ok.json()["revision"] >= 1
        incoherent = {
            **body,
            "expected_revision": ok.json()["revision"],
            "settings": _settings(min_solver_owners=4, min_panel=3),
        }
        assert (
            await client.post(_SETTINGS_URL, headers=_ADMIN, json=incoherent)
        ).status_code == 422

    async def test_dueling_ships_off_and_refuses_a_season_below_two_epochs(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Dueling is off by default and a revision written before the fields
        existed reads as off with one round per season; enabling it needs a
        season of at least two epochs."""
        _install(app, session_maker)
        older = _settings()
        older.pop("dueling_enabled")
        older.pop("rounds_per_season")
        legacy = GeneratorCompetitionSettings.model_validate(older)
        assert (legacy.dueling_enabled, legacy.rounds_per_season) == (False, 1)
        board = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
        assert board["effective"]["settings"]["dueling_enabled"] is False
        assert board["effective"]["settings"]["rounds_per_season"] == 1

        body = {
            "expected_revision": 0,
            "settings": _settings(
                epochs_per_round=1, rounds_per_season=1, dueling_enabled=True
            ),
            "reason": "turn the dueling seasons on",
            "confirmation": generator_settings_confirmation("shadow"),
        }
        short = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert short.status_code == 422
        assert "at least 2 epochs" in short.text
        # One-epoch rounds are still fine without dueling, and two of them
        # make a safe season.
        body["settings"] = _settings(
            epochs_per_round=1, rounds_per_season=2, dueling_enabled=True
        )
        ok = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert ok.status_code == 200, ok.text
        stored = ok.json()["settings"]
        assert (stored["dueling_enabled"], stored["rounds_per_season"]) == (True, 2)

    async def test_enforce_needs_its_own_confirmation(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        assert generator_settings_confirmation("enforce") == (
            "APPLY GENERATOR COMPETITION ENFORCE"
        )
        body = {
            "expected_revision": 0,
            "settings": _settings(mode="enforce"),
            "reason": "mark qualified generators weight-eligible",
            "confirmation": generator_settings_confirmation("shadow"),
        }
        refused = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert refused.status_code == 409
        assert "APPLY GENERATOR COMPETITION ENFORCE" in refused.text
        body["confirmation"] = generator_settings_confirmation("enforce")
        ok = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert ok.status_code == 200, ok.text
        board = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
        assert board["effective"]["settings"]["mode"] == "enforce"


class TestUpload:
    async def test_closed_lane_refuses_uploads(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        resp = await client.post(
            "/api/v1/generator/submissions", json=_upload_body(_MINER, _archive())
        )
        assert resp.status_code == 403

    async def test_signed_upload_is_stored_privately_and_supersedes(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        raw = _archive("one")
        accepted = await _upload(client, raw)
        assert accepted["status"] == "active" and accepted["superseded"] == []
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None and row.source_bytes == raw
            assert row.owner_key.startswith("coldkey:")
            assert row.module == "example.com/gen" and row.file_count == 2
        listing = await client.get(
            "/api/v1/generator/submissions", params={"hotkey": _MINER.ss58_address}
        )
        item = listing.json()["submissions"][0]
        assert item["source_sha256"] == hashlib.sha256(raw).hexdigest()
        assert "source_base64" not in listing.text and item["latest_run"] is None

        dup = await client.post(
            "/api/v1/generator/submissions", json=_upload_body(_MINER, raw)
        )
        assert dup.status_code == 409
        cooldown = await client.post(
            "/api/v1/generator/submissions", json=_upload_body(_MINER, _archive("two"))
        )
        assert cooldown.status_code == 429 and "Retry-After" in cooldown.headers

        await _skip_cooldown(session_maker)
        second = await _upload(client, _archive("two"))
        assert second["superseded"] == [accepted["submission_id"]]
        async with session_maker() as session:
            first = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert first is not None and first.status == "superseded"

    async def test_named_upload_shows_name_version_and_avatar(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        body = {**_upload_body(_MINER, _archive("named")), "name": "  Needle Forge  "}
        resp = await client.post("/api/v1/generator/submissions", json=body)
        assert resp.status_code == 200, resp.text
        accepted = resp.json()
        # Surrounding whitespace is trimmed, as the miner CLI also does.
        assert accepted["name"] == "Needle Forge"
        async with session_maker() as session:
            session.add(
                MinerAvatar(
                    miner_hotkey=_MINER.ss58_address,
                    object_key="avatars/test.png",
                    content_type="image/png",
                    sha256="ab" * 32,
                    nonce=uuid4(),
                )
            )
            await session.commit()
        await _skip_cooldown(session_maker)
        second = await _upload(client, _archive("unnamed"))
        assert second["name"] is None

        listing = (
            await client.get(
                "/api/v1/generator/submissions",
                params={"hotkey": _MINER.ss58_address},
            )
        ).json()["submissions"]
        by_id = {item["submission_id"]: item for item in listing}
        named = by_id[accepted["submission_id"]]
        unnamed = by_id[second["submission_id"]]
        assert (named["name"], named["version"]) == ("Needle Forge", 1)
        assert (unnamed["name"], unnamed["version"]) == (None, 2)
        avatar = f"/api/v1/public/miners/{_MINER.ss58_address}/avatar"
        assert named["avatar_url"] == unnamed["avatar_url"] == avatar

        detail = await client.get(
            f"/api/v1/generator/submissions/{accepted['submission_id']}"
        )
        assert detail.status_code == 200, detail.text
        payload = detail.json()
        assert payload["submission"]["name"] == "Needle Forge"
        assert payload["submission"]["status"] == "superseded"
        assert [v["submission_id"] for v in payload["versions"]] == [
            second["submission_id"],
            accepted["submission_id"],
        ]
        # No round has scored this generator yet, and source never leaves.
        assert payload["rounds"] == []
        assert "source_base64" not in detail.text
        assert detail.headers["cache-control"].startswith("public, max-age=30")
        missing = await client.get(f"/api/v1/generator/submissions/{uuid4()}")
        assert missing.status_code == 404

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "zero\u200bwidth",
        ],
    )
    async def test_invalid_names_are_refused_before_anything_is_stored(
        self,
        name: str,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        body = {**_upload_body(_MINER, _archive("bad-name")), "name": name}
        resp = await client.post("/api/v1/generator/submissions", json=body)
        assert resp.status_code == 422, resp.text
        terms = (
            await client.get(
                "/api/v1/generator/upload-terms",
                params={"hotkey": _MINER.ss58_address, "name": name},
            )
        ).json()
        assert any("generator name" in blocker for blocker in terms["blockers"])
        async with session_maker() as session:
            assert (
                await session.scalar(
                    select(func.count()).select_from(GeneratorSubmission)
                )
                == 0
            )

    async def test_a_reserved_handle_is_refused_in_terms_and_upload(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.api_server.endpoints.generator as endpoint

        seen: list[tuple[str, str, str | None]] = []

        async def _reserved(
            _session: AsyncSession,
            *,
            netuid: int,
            agent_name: str,
            miner_hotkey: str,
            miner_coldkey: str | None,
        ) -> str | None:
            assert netuid > 0
            seen.append((agent_name, miner_hotkey, miner_coldkey))
            if agent_name.lower().startswith("taken"):
                return "handle 'taken' is reserved to another miner family"
            return None

        monkeypatch.setattr(endpoint, "upload_name_is_reserved", _reserved)
        _install(app, session_maker)
        await _open_lane(client)
        terms = (
            await client.get(
                "/api/v1/generator/upload-terms",
                params={"hotkey": _MINER.ss58_address, "name": "Taken v2"},
            )
        ).json()
        assert terms["blockers"] == [
            "handle 'taken' is reserved to another miner family"
        ]
        # Terms check the same on-chain coldkey the upload will.
        assert seen[-1] == (
            "Taken v2",
            _MINER.ss58_address,
            f"{_MINER_COLDKEY[:-2]}00",
        )
        body = {**_upload_body(_MINER, _archive("taken")), "name": "Taken v2"}
        refused = await client.post("/api/v1/generator/submissions", json=body)
        assert refused.status_code == 409
        assert "reserved" in refused.text
        # The upload checks against the coldkey that owns the hotkey on chain.
        assert seen[-1] == ("Taken v2", _MINER.ss58_address, f"{_MINER_COLDKEY[:-2]}00")
        free = {**_upload_body(_MINER, _archive("free")), "name": "Free name"}
        assert (
            await client.post("/api/v1/generator/submissions", json=free)
        ).status_code == 200

    async def test_the_public_default_has_no_public_detail(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive("default"))
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None
            row.public_default = True
            await session.commit()
        resp = await client.get(
            f"/api/v1/generator/submissions/{accepted['submission_id']}"
        )
        assert resp.status_code == 404

    async def test_repacked_tree_is_a_duplicate_for_anyone(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        files = {
            "go.mod": b"module example.com/gen\n\ngo 1.23\n",
            "main.go": b"package main\nfunc main(){}\n",
        }
        await _upload(client, _archive(files=files))
        # Same files, different archive bytes (an extra root dir entry).
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            root = tarfile.TarInfo("./")
            root.type = tarfile.DIRTYPE
            tar.addfile(root)
            for name, data in files.items():
                info = tarfile.TarInfo(f"./{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        repacked = gzip.compress(buf.getvalue(), mtime=0)
        resp = await client.post(
            "/api/v1/generator/submissions", json=_upload_body(_OTHER_MINER, repacked)
        )
        assert resp.status_code == 409 and "source files" in resp.text

    @pytest.mark.parametrize(
        ("case", "status"),
        [
            ("bad_signature", 400),
            ("sha_mismatch", 400),
            ("unvendored", 400),
            ("unregistered", 400),
        ],
    )
    async def test_upload_rejections(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        case: str,
        status: int,
    ) -> None:
        _install(
            app,
            session_maker,
            registered=(_OTHER_MINER,) if case == "unregistered" else (_MINER,),
        )
        await _open_lane(client)
        raw = _archive()
        body = _upload_body(_MINER, raw)
        if case == "bad_signature":
            body["signature"] = "00" * 64
        elif case == "sha_mismatch":
            body = _upload_body(_MINER, raw, sha="ab" * 32)
        elif case == "not_gzip":
            body = _upload_body(_MINER, b"plain bytes")
        elif case == "no_go_mod":
            body = _upload_body(_MINER, _archive(files={"main.go": b"package main\n"}))
        elif case == "unvendored":
            body = _upload_body(
                _MINER,
                _archive(
                    files={
                        "go.mod": b"module x\n\ngo 1.23\n\nrequire y v1.0.0\n",
                        "main.go": b"package main\n",
                    }
                ),
            )
        resp = await client.post("/api/v1/generator/submissions", json=body)
        assert resp.status_code == status, resp.text
        async with session_maker() as session:
            count = await session.scalar(
                select(func.count()).select_from(GeneratorSubmission)
            )
            assert count == 0


class TestScorer:
    async def test_scorer_endpoints_require_the_token(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        assert (await client.get("/api/v1/generator-scorer/work")).status_code == 401
        bad = {"Authorization": "Bearer nope"}
        assert (
            await client.get("/api/v1/generator-scorer/work", headers=bad)
        ).status_code == 401
        app.state.config = replace(app.state.config, generator_scorer_token=None)
        assert (
            await client.get("/api/v1/generator-scorer/work", headers=_SCORER)
        ).status_code == 503

    async def test_qualification_follows_the_round_contract(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """After v14 activates, a qualification run accepts v14 packs, so a
        generator qualifies on the policy it will emit in rounds."""
        import ditto.api_server.generator_rounds as rounds_mod

        async def _active(_session: AsyncSession, **_: Any) -> int:
            return 14

        monkeypatch.setattr(rounds_mod, "active_bench_version", _active)
        _install(app, session_maker)
        await _open_lane(client)
        await _upload(client, _archive("gen14"))
        resp = await client.get(
            "/api/v1/generator-scorer/work",
            headers=_SCORER,
            params={
                "scorer_id": "scorer-1",
                "scorer_version": "challenge-scorer/6",
                "grading_bench_versions": "13,14",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["work"]["bench_version"] == 14

    async def test_qualification_matches_the_scorers_advertised_versions(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A scorer that advertises no grading versions is v13-only, never
        inferred from its version string, so it qualifies at v13 even with
        v14 active; the advertised list is stored and shown in Backroom."""
        import ditto.api_server.generator_rounds as rounds_mod

        async def _active(_session: AsyncSession, **_: Any) -> int:
            return 14

        monkeypatch.setattr(rounds_mod, "active_bench_version", _active)
        _install(app, session_maker)
        await _open_lane(client)
        await _upload(client, _archive("legacy"))
        legacy = {"scorer_id": "scorer-old", "scorer_version": "challenge-scorer/5"}
        resp = await client.get(
            "/api/v1/generator-scorer/work", headers=_SCORER, params=legacy
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["work"]["bench_version"] == 13
        status = (
            await client.get(
                "/api/v1/admin/generator-competition/scorer", headers=_ADMIN
            )
        ).json()
        (scorer,) = status["scorers"]
        assert scorer["grading_bench_versions"] is None
        assert scorer["effective_grading_bench_versions"] == [13]
        assert status["round_contract"] == 14
        assert status["supports_round_contract"] is False

        current = {
            "scorer_id": "scorer-new",
            "scorer_version": "challenge-scorer/6",
            "grading_bench_versions": "13,14",
        }
        resp = await client.get(
            "/api/v1/generator-scorer/work", headers=_SCORER, params=current
        )
        assert resp.status_code == 200, resp.text
        status = (
            await client.get(
                "/api/v1/admin/generator-competition/scorer", headers=_ADMIN
            )
        ).json()
        assert status["live_scorer_id"] == "scorer-new"
        assert status["supports_round_contract"] is True
        newest = next(s for s in status["scorers"] if s["scorer_id"] == "scorer-new")
        assert newest["grading_bench_versions"] == [13, 14]
        assert newest["effective_grading_bench_versions"] == [13, 14]
        for bad in ("14,13", "13,,14", "x"):
            resp = await client.get(
                "/api/v1/generator-scorer/work",
                headers=_SCORER,
                params={**current, "grading_bench_versions": bad},
            )
            assert resp.status_code == 422, bad

    async def test_qualification_loop(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        assert (await _lease(client)) is None
        raw = _archive("gen")
        accepted = await _upload(client, raw)

        work = await _lease(client)
        assert work["submission_id"] == accepted["submission_id"]
        assert base64.b64decode(work["source_base64"]) == raw
        assert len(work["seeds"]) == 2 and len(set(work["seeds"])) == 2
        assert all(len(seed) == 64 for seed in [*work["seeds"], work["probe_seed"]])
        assert work["probe_seed"] not in work["seeds"] and work["cases_per_seed"] == 8
        assert "panel" not in work
        # Qualification requests the round contract rounds open at now.
        assert work["bench_version"] == 13
        # A second scorer gets nothing while the lease is live.
        assert (await _lease(client)) is None

        result = _result(work, tag="gen")
        resp = await _post(client, result)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "qualified" and body["submission_status"] == "active"
        assert body["score"] is None
        assert (await _post(client, result)).status_code == 409  # replay
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None and row.lease_id is None
            assert row.qualified_at is not None
        # A qualified generator is not leased again: rounds take over.
        assert (await _lease(client)) is None

        run_detail = await client.get(
            f"/api/v1/admin/generator-competition/runs/{work['run_id']}",
            headers=_ADMIN,
        )
        assert run_detail.status_code == 200
        detail = run_detail.json()
        assert detail["seeds"] == work["seeds"]
        assert detail["evaluation"]["deterministic"] is True
        assert work["probe_seed"] not in run_detail.text
        assert "source_base64" not in run_detail.text
        listing = await client.get(
            "/api/v1/generator/submissions", params={"hotkey": _MINER.ss58_address}
        )
        item = listing.json()["submissions"][0]
        assert item["qualified_at"] is not None and item["next_run_at"] is None
        assert item["latest_run"]["status"] == "qualified"

    @pytest.mark.parametrize(
        ("case", "outcome"),
        [
            ("build_failed", "build_failed"),
            ("crash", "generation_failed"),
            ("invalid_pack", "invalid_pack"),
            ("nondeterministic", "nondeterministic"),
        ],
    )
    async def test_generator_failures_reject_the_submission(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        case: str,
        outcome: str,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        work = await _lease(client)
        if case == "build_failed":
            result = _result(work, tag="x", build_ok=False)
        elif case == "crash":
            result = _result(
                work,
                tag="x",
                deterministic=None,
                seed_overrides={"error": "generator generate: exit: exit 3: boom"},
            )
        elif case == "invalid_pack":
            result = _result(
                work,
                tag="x",
                seed_overrides={
                    "validation": {
                        "valid": False,
                        "issues": [
                            {"case_id": "c0", "rule": "grounding", "message": "m"}
                        ],
                    }
                },
            )
        else:
            result = _result(work, tag="x", deterministic=False)
        resp = await _post(client, result)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "invalid"
        assert resp.json()["outcome"] == outcome
        assert resp.json()["submission_status"] == "rejected"
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None and row.status_reason is not None
            assert row.status_reason.startswith(outcome)
        assert (await _lease(client)) is None

    async def test_scorer_faults_never_reject_the_generator(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Run d62c9ab8: a stale scorer refused cases_per_seed and Platform
        rejected the generator. A fault, reported or legacy, backs off."""
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        sub_id = accepted["submission_id"]
        work = await _lease(client)
        fault = {
            "work": "qualification",
            "lease_id": work["lease_id"],
            "run_id": work["run_id"],
            "submission_id": sub_id,
            "error_kind": "unsupported_request",
            "detail": "generator request outside this scorer's contract: "
            "request cases must be in 8..64",
            "scorer_version": "challenge-scorer/4",
        }
        wrong = {**fault, "lease_id": str(uuid4())}
        assert (
            await client.post("/api/v1/generator-scorer/fault", json=fault)
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/generator-scorer/fault", headers=_SCORER, json=wrong
            )
        ).status_code == 409
        resp = await client.post(
            "/api/v1/generator-scorer/fault", headers=_SCORER, json=fault
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["action"] == "backed_off"
        assert resp.json()["submission_status"] == "active"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(sub_id))
            run = await session.get(GeneratorRun, UUID(work["run_id"]))
            assert row is not None and run is not None
            assert row.status == "active" and row.lease_id is None
            assert (row.status_reason or "").startswith("scorer fault")
            assert row.next_run_at > datetime.now(UTC)
            assert run.status == "abandoned"
            assert run.outcome == "scorer_unsupported_request"
            assert run.scorer_version == "challenge-scorer/4"
        # Backing off: nothing to lease until the backoff passes.
        assert (await _lease(client)) is None
        # The run's result can no longer report.
        assert (await _post(client, _result(work, tag="x"))).status_code == 409

        # A legacy scorer reports its refusal as each seed's error.
        await _make_due(session_maker, sub_id)
        work = await _lease(client)
        refusal = "request cases must be in 8..64"
        legacy = _result(
            work, tag="x", deterministic=None, seed_overrides={"error": refusal}
        )
        legacy["probe"]["error"] = refusal
        resp = await _post(client, legacy)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "abandoned"
        assert resp.json()["outcome"] == "scorer_unsupported_request"
        assert resp.json()["submission_status"] == "active"

        # Once a capable scorer runs it, it qualifies.
        await _make_due(session_maker, sub_id)
        work = await _lease(client)
        assert (await _post(client, _result(work, tag="ok"))).json()[
            "status"
        ] == "qualified"

    async def test_scorer_capability_gates_leases_and_settings(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A scorer advertising MaxCases 64 is never leased a 70-case run, and
        an operator cannot raise cases_per_seed past it without overriding."""
        _install(app, session_maker)
        await _open_lane(client, cases_per_seed=70)
        await _upload(client, _archive())
        stale: dict[str, str | int] = {
            "scorer_id": "ditto-generator-scorer-prod",
            "scorer_version": "challenge-scorer/4",
            "min_cases": 8,
            "max_cases": 64,
            "sandbox": "docker",
            "build_revision": "a" * 40,
        }
        resp = await client.get(
            "/api/v1/generator-scorer/work", headers=_SCORER, params=stale
        )
        assert resp.status_code == 200 and resp.json()["work"] is None
        status = (
            await client.get(
                "/api/v1/admin/generator-competition/scorer", headers=_ADMIN
            )
        ).json()
        assert status["live_scorer_id"] == "ditto-generator-scorer-prod"
        assert status["cases_per_seed"] == 70
        assert status["supports_cases_per_seed"] is False
        assert "8..64" in status["refusal"]
        (scorer,) = status["scorers"]
        assert scorer["max_cases"] == 64 and scorer["live"] is True
        assert scorer["build_revision"] == "a" * 40
        assert scorer["last_poll"] == "qualification"

        # Raising (or keeping) cases_per_seed above the live scorer is refused.
        current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
        settings = _settings(cases_per_seed=72)
        body = {
            "expected_revision": current["effective"]["revision"],
            "settings": settings,
            "reason": "raise the case count",
            "actor": "backroom:test",
            "confirmation": generator_settings_confirmation(settings["mode"]),
        }
        refused = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert refused.status_code == 409 and "8..64" in refused.text
        allowed = await client.post(
            _SETTINGS_URL,
            headers=_ADMIN,
            json={**body, "override_scorer_capability": True},
        )
        assert allowed.status_code == 200, allowed.text

        # A capable scorer polls: it leases, and the status flips.
        capable: dict[str, str | int] = {
            **stale,
            "max_cases": 80,
            "build_revision": "b" * 40,
        }
        resp = await client.get(
            "/api/v1/generator-scorer/work", headers=_SCORER, params=capable
        )
        assert resp.status_code == 200
        work = resp.json()["work"]
        assert work is not None and work["cases_per_seed"] == 72
        status = (
            await client.get(
                "/api/v1/admin/generator-competition/scorer", headers=_ADMIN
            )
        ).json()
        assert status["supports_cases_per_seed"] is True and status["refusal"] is None
        assert status["scorers"][0]["build_revision"] == "b" * 40

        # Half-advertised bounds are malformed; a legacy poll (no version)
        # leaves the heartbeat alone and is not gated.
        bad: dict[str, str | int] = {**capable}
        del bad["max_cases"]
        assert (
            await client.get(
                "/api/v1/generator-scorer/work", headers=_SCORER, params=bad
            )
        ).status_code == 422

    async def test_results_must_match_the_lease(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        await _upload(client, _archive())
        work = await _lease(client)
        swapped = _result(work, tag="x")
        swapped["seeds"][0]["seed"] = "ab" * 32  # not a seed Platform issued
        assert (await _post(client, swapped)).status_code == 409
        wrong_probe = _result(work, tag="x")
        wrong_probe["probe"]["seed"] = "cd" * 32
        assert (await _post(client, wrong_probe)).status_code == 409
        unchecked = _result(work, tag="x", deterministic=None)
        assert (await _post(client, unchecked)).status_code == 409
        short = _result(work, tag="x")
        short["seeds"][1]["validation"]["cases"] = short["seeds"][1]["validation"][
            "cases"
        ][:5]
        assert (await _post(client, short)).status_code == 409
        assert (await _post(client, _result(work, tag="x"))).status_code == 200

    async def test_behavioral_copy_on_the_probe_seed_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        original = await _upload(client, _archive("original"))
        work = await _lease(client)
        assert (await _post(client, _result(work, tag="a", probe_tag="same"))).json()[
            "status"
        ] == "qualified"

        # A cosmetically different archive from another owner emits the same
        # cases on the probe seed: same program, rejected.
        copy = await _upload(client, _archive("renamed"), key=_OTHER_MINER)
        work2 = await _lease(client)
        assert work2["probe_seed"] == work["probe_seed"]
        resp = await _post(client, _result(work2, tag="b", probe_tag="same"))
        assert resp.json()["status"] == "copy"
        assert resp.json()["submission_status"] == "rejected"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(copy["submission_id"]))
            assert row is not None and row.status_reason is not None
            assert original["submission_id"] in row.status_reason

        # Rotating the probe seed starts a new comparison epoch.
        rotated = await client.post(
            "/api/v1/admin/generator-competition/probe/rotate",
            headers=_ADMIN,
            json={
                "reason": "suspected probe leak",
                "confirmation": PROBE_ROTATION_CONFIRMATION,
            },
        )
        assert rotated.status_code == 200, rotated.text
        probe = rotated.json()
        assert probe["current"]["epoch"] == 2 and len(probe["history"]) == 2
        assert probe["history"][1]["probed_submissions"] == 2
        assert "seed" not in probe["current"]
        # Rotation re-qualifies every active generator on the new probe.
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(original["submission_id"])
            )
            assert row is not None and row.qualified_at is None
        async with session_maker() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(GeneratorProbeEpoch)
                    .where(GeneratorProbeEpoch.retired_at.is_(None))
                )
            ) == 1

    async def test_expired_leases_rotate_seeds(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        first = await _lease(client)
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()
        second = await _lease(client)
        assert second["run_id"] != first["run_id"]
        assert not set(second["seeds"]) & set(first["seeds"])
        assert (await _post(client, _result(first, tag="x"))).status_code == 409
        async with session_maker() as session:
            old = await session.get(GeneratorRun, UUID(first["run_id"]))
            assert old is not None and old.status == "abandoned"

    async def test_a_lapsed_lease_cannot_report(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        work = await _lease(client)
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()
        resp = await _post(client, _result(work, tag="late"))
        assert resp.status_code == 409 and "expired" in resp.text
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            assert row is not None and row.qualified_at is None

    async def test_a_run_leased_before_a_probe_rotation_cannot_qualify(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        work = await _lease(client)
        rotated = await client.post(
            "/api/v1/admin/generator-competition/probe/rotate",
            headers=_ADMIN,
            json={
                "reason": "rotate while a run is leased",
                "confirmation": PROBE_ROTATION_CONFIRMATION,
            },
        )
        assert rotated.status_code == 200, rotated.text
        resp = await _post(client, _result(work, tag="stale"))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "abandoned"
        async with session_maker() as session:
            row = await session.get(
                GeneratorSubmission, UUID(accepted["submission_id"])
            )
            run = await session.get(GeneratorRun, UUID(work["run_id"]))
            assert row is not None and row.qualified_at is None
            assert run is not None and run.outcome == "probe_rotated"
        again = await _lease(client)
        assert again["run_id"] != work["run_id"]
        assert again["probe_seed"] != work["probe_seed"]

    async def test_validator_ledger_is_shadow(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        _install_chain(app)
        resp = await client.get(
            "/api/v1/scoring/generator-ledger", headers=_ledger_headers()
        )
        assert resp.status_code == 200
        assert resp.json()["entries"] == [] and resp.json()["mode"] == "off"
        assert (await client.get("/api/v1/scoring/generator-ledger")).status_code == 401


class TestOperatorActions:
    async def test_a_requalification_during_a_run_survives_its_result(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        sub_id = accepted["submission_id"]
        work = await _lease(client)
        resp = await client.post(
            f"/api/v1/admin/generator-competition/submissions/{sub_id}/rescore",
            headers=_ADMIN,
            json={"expected_status": "active", "reason": "re-check after a fix"},
        )
        assert resp.status_code == 200, resp.text
        assert (await _post(client, _result(work, tag="r"))).json()[
            "status"
        ] == "qualified"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(sub_id))
            assert row is not None and row.qualified_at is None
        rerun = await _lease(client)
        assert rerun is not None and rerun["run_id"] != work["run_id"]

    async def test_requalify_and_reject(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        sub_id = accepted["submission_id"]
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"
        work = await _lease(client)
        assert (await _post(client, _result(work, tag="r"))).json()[
            "status"
        ] == "qualified"
        assert (await _lease(client)) is None  # qualified generators idle here

        body = {"expected_status": "active", "reason": "re-check after a fix"}
        assert (await client.post(f"{base}/rescore", json=body)).status_code == 401
        stale = {**body, "expected_status": "rejected"}
        assert (
            await client.post(f"{base}/rescore", headers=_ADMIN, json=stale)
        ).status_code == 409
        resp = await client.post(f"{base}/rescore", headers=_ADMIN, json=body)
        assert resp.status_code == 200, resp.text
        async with session_maker() as session:
            audit = (
                await session.scalars(
                    select(GeneratorOperatorAction).where(
                        GeneratorOperatorAction.subject == sub_id
                    )
                )
            ).all()
            assert [a.action for a in audit] == ["rescore"]
            assert audit[0].reason == body["reason"]
        rerun = await _lease(client)
        assert rerun is not None and rerun["submission_id"] == sub_id

        reject = {
            "expected_status": "active",
            "reason": "copy of another miner's generator",
        }
        assert (
            await client.post(f"{base}/reject", headers=_ADMIN, json=reject)
        ).status_code == 409  # no confirmation
        reject["confirmation"] = REJECT_SUBMISSION_CONFIRMATION
        resp = await client.post(f"{base}/reject", headers=_ADMIN, json=reject)
        assert resp.status_code == 200, resp.text
        detail = resp.json()
        assert detail["summary"]["status"] == "rejected"
        assert detail["summary"]["status_reason"].startswith("operator (")
        assert detail["lease_run_id"] is None
        assert [r["status"] for r in detail["runs"]] == ["abandoned", "qualified"]
        assert detail["summary"]["qualified_at"] is None
        # The in-flight run can no longer report.
        assert (await _post(client, _result(rerun, tag="r2"))).status_code == 409
        assert (
            await client.post(
                f"{base}/reject",
                headers=_ADMIN,
                json={**reject, "expected_status": "rejected"},
            )
        ).status_code == 409

    async def _rejected_by_scorer(
        self, client: httpx.AsyncClient, raw: bytes, key=_MINER
    ) -> dict[str, Any]:
        accepted = await _upload(client, raw, key)
        work = await _lease(client)
        result = _result(work, tag="x", build_ok=False)
        assert (await _post(client, result)).json()["submission_status"] == "rejected"
        detail = await client.get(
            "/api/v1/admin/generator-competition/submissions/"
            f"{accepted['submission_id']}",
            headers=_ADMIN,
        )
        assert detail.status_code == 200, detail.text
        return detail.json()

    async def test_reinstate_returns_a_rejection_to_qualification(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        detail = await self._rejected_by_scorer(client, _archive())
        sub_id = detail["summary"]["submission_id"]
        assert detail["operator_ruling"] is False
        assert detail["reinstate_blockers"] == []
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"
        body = {
            "expected_status": "rejected",
            "expected_status_reason": detail["summary"]["status_reason"],
            "reason": "scorer was stale; not the miner's fault",
            "actor": "backroom:test",
            "confirmation": REINSTATE_SUBMISSION_CONFIRMATION,
        }
        assert (await client.post(f"{base}/reinstate", json=body)).status_code == 401
        wrong = {**body, "confirmation": "REINSTATE"}
        assert (
            await client.post(f"{base}/reinstate", headers=_ADMIN, json=wrong)
        ).status_code == 409
        stale = {**body, "expected_status_reason": "something else"}
        resp = await client.post(f"{base}/reinstate", headers=_ADMIN, json=stale)
        assert resp.status_code == 409 and "status_reason" in resp.text

        resp = await client.post(f"{base}/reinstate", headers=_ADMIN, json=body)
        assert resp.status_code == 200, resp.text
        out = resp.json()
        assert out["summary"]["status"] == "active"
        assert out["summary"]["status_reason"] is None
        assert out["summary"]["qualified_at"] is None
        assert out["reinstate_blockers"] == []
        async with session_maker() as session:
            audit = (
                await session.scalars(
                    select(GeneratorOperatorAction).where(
                        GeneratorOperatorAction.subject == sub_id
                    )
                )
            ).all()
            assert [a.action for a in audit] == ["reinstate"]
            assert audit[0].actor == "backroom:test"
            assert audit[0].detail is not None
            assert (
                audit[0].detail["previous_status_reason"]
                == (detail["summary"]["status_reason"])
            )
        # A fresh qualification run on fresh seeds.
        rerun = await _lease(client)
        assert rerun is not None and rerun["submission_id"] == sub_id
        assert (await _post(client, _result(rerun, tag="ok"))).json()[
            "status"
        ] == "qualified"
        # Replaying the same request is refused: it is no longer rejected.
        again = await client.post(f"{base}/reinstate", headers=_ADMIN, json=body)
        assert again.status_code == 409

    async def test_reinstate_refuses_an_operator_ruling_without_override(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _archive())
        sub_id = accepted["submission_id"]
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"
        resp = await client.post(
            f"{base}/reject",
            headers=_ADMIN,
            json={
                "expected_status": "active",
                "reason": "copy of another miner's generator",
                "confirmation": REJECT_SUBMISSION_CONFIRMATION,
            },
        )
        assert resp.status_code == 200, resp.text
        detail = resp.json()
        assert detail["operator_ruling"] is True
        assert any("operator ruling" in b for b in detail["reinstate_blockers"])
        body = {
            "expected_status": "rejected",
            "expected_status_reason": detail["summary"]["status_reason"],
            "reason": "ruling was a mistake after review",
            "confirmation": REINSTATE_SUBMISSION_CONFIRMATION,
        }
        refused = await client.post(f"{base}/reinstate", headers=_ADMIN, json=body)
        assert refused.status_code == 409 and "operator ruling" in refused.text
        resp = await client.post(
            f"{base}/reinstate",
            headers=_ADMIN,
            json={**body, "override_operator_ruling": True},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["summary"]["status"] == "active"
        async with session_maker() as session:
            audit = (
                await session.scalars(
                    select(GeneratorOperatorAction)
                    .where(GeneratorOperatorAction.subject == sub_id)
                    .order_by(GeneratorOperatorAction.id)
                )
            ).all()
            assert [a.action for a in audit] == ["reject", "reinstate"]
            assert audit[1].detail is not None
            assert audit[1].detail["operator_ruling"] is True
            assert audit[1].detail["override_operator_ruling"] is True

    async def test_reinstate_never_resurrects_a_superseded_choice(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        detail = await self._rejected_by_scorer(client, _archive("one"))
        sub_id = detail["summary"]["submission_id"]
        await _skip_cooldown(session_maker)
        newer = await _upload(client, _archive("two"))
        # The rejected row is not active, so the upload superseded nothing.
        assert newer["superseded"] == []
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"
        detail = (await client.get(base, headers=_ADMIN)).json()
        assert detail["reinstate_blockers"], detail
        body = {
            "expected_status": "rejected",
            "expected_status_reason": detail["summary"]["status_reason"],
            "reason": "scorer was stale; not the miner's fault",
            "confirmation": REINSTATE_SUBMISSION_CONFIRMATION,
            "override_operator_ruling": True,
        }
        resp = await client.post(f"{base}/reinstate", headers=_ADMIN, json=body)
        assert resp.status_code == 409
        assert "active submission" in resp.text
        assert newer["submission_id"] in resp.text
        # Even once the newer upload is itself rejected, it is still the
        # miner's latest choice.
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(newer["submission_id"]))
            assert row is not None
            row.status = "rejected"
            row.status_reason = "build_failed: x"
            await session.commit()
        resp = await client.post(f"{base}/reinstate", headers=_ADMIN, json=body)
        assert resp.status_code == 409 and "newer submission" in resp.text
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(sub_id))
            assert row is not None and row.status == "rejected"

    async def test_a_withdraw_upload_restores_the_generator_it_superseded(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """SN-487: an upload made to fail ("withdrawn by owner ... not meant
        to run") hands the hotkey back to the generator it superseded, which
        qualifies again; reinstating the upload supersedes it again."""
        _install(app, session_maker)
        await _open_lane(client)
        first = (await _upload(client, _archive("one")))["submission_id"]
        assert (await _post(client, _result(await _lease(client), tag="one"))).json()[
            "status"
        ] == "qualified"
        await _skip_cooldown(session_maker)
        withdraw = await _upload(client, _archive("two"))
        assert withdraw["superseded"] == [first]
        work = await _lease(client)
        assert work["submission_id"] == withdraw["submission_id"]
        failed = _result(
            work,
            tag="two",
            seed_overrides={
                "valid": False,
                "error": "withdrawn by owner: this upload only replaces my "
                "entry; it is not meant to run",
            },
        )
        assert (await _post(client, failed)).json()["submission_status"] == "rejected"

        admin = "/api/v1/admin/generator-competition/submissions"
        restored = (await client.get(f"{admin}/{first}", headers=_ADMIN)).json()
        assert restored["summary"]["status"] == "active"
        assert restored["summary"]["status_reason"] == restored_reason(
            UUID(withdraw["submission_id"])
        )
        assert restored["summary"]["qualified_at"] is None
        # Re-qualified on fresh seeds before it can hold a column again.
        rerun = await _lease(client)
        assert rerun is not None and rerun["submission_id"] == first
        assert (await _post(client, _result(rerun, tag="one-again"))).json()[
            "status"
        ] == "qualified"

        # The rejection was a scorer fault after all: reinstating the upload
        # supersedes the restored generator again, as the upload did.
        detail = (
            await client.get(f"{admin}/{withdraw['submission_id']}", headers=_ADMIN)
        ).json()
        assert detail["reinstate_blockers"] == []
        resp = await client.post(
            f"{admin}/{withdraw['submission_id']}/reinstate",
            headers=_ADMIN,
            json={
                "expected_status": "rejected",
                "expected_status_reason": detail["summary"]["status_reason"],
                "reason": "scorer was stale; not the miner's fault",
                "actor": "backroom:test",
                "confirmation": REINSTATE_SUBMISSION_CONFIRMATION,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["summary"]["status"] == "active"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(first))
            assert row is not None and row.status == "superseded"
            assert row.status_reason == f"superseded by {withdraw['submission_id']}"
            audit = (
                await session.scalars(
                    select(GeneratorOperatorAction).where(
                        GeneratorOperatorAction.subject == withdraw["submission_id"]
                    )
                )
            ).one()
            assert audit.detail is not None
            assert audit.detail["superseded"] == [first]

    async def test_an_operator_reject_does_not_restore_the_superseded_row(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        first = (await _upload(client, _archive("one")))["submission_id"]
        await _skip_cooldown(session_maker)
        second = (await _upload(client, _archive("two")))["submission_id"]
        resp = await client.post(
            f"/api/v1/admin/generator-competition/submissions/{second}/reject",
            headers=_ADMIN,
            json={
                "expected_status": "active",
                "reason": "copy of another miner's generator",
                "confirmation": REJECT_SUBMISSION_CONFIRMATION,
            },
        )
        assert resp.status_code == 200, resp.text
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(first))
            assert row is not None and row.status == "superseded"


_SOURCE_READER = {**_ADMIN, "X-Admin-Actor": "backroom:test"}
_WORLD = b'{"cases": [{"id": "v3h1-q1", "question": "Which city?"}]}\n'


def _world_archive() -> bytes:
    """A generator that ships its cases as a data file, like a hand-built set."""
    return _archive(
        files={
            "go.mod": b"module example.com/worlds\n\ngo 1.23\n",
            "main.go": (
                b'package main\n\nfunc main() {\n\tload("data/world1.json")\n}\n'
            ),
            "data/world1.json": _WORLD,
            "data/table.bin": b"\x00\xff\x00\xff\x00",
        }
    )


class TestSourceReads:
    async def test_operator_reads_source_and_every_read_is_audited(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A generator's cases can be audited from its source before any round.

        The manifest, an excerpt and a search each serve miner source to a
        human, so each leaves an audit row naming the generator submission.
        """
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _world_archive())
        sub_id = accepted["submission_id"]
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"

        listing = await client.get(f"{base}/source-files", headers=_SOURCE_READER)
        assert listing.status_code == 200, listing.text
        manifest = listing.json()
        assert manifest["submission_id"] == sub_id
        assert manifest["source_sha256"] == accepted["source_sha256"]
        assert manifest["file_count"] == 4
        assert [row["path"] for row in manifest["files"]] == [
            "data/table.bin",
            "data/world1.json",
            "go.mod",
            "main.go",
        ]
        assert manifest["opaque_blobs"] == [
            {"path": "data/table.bin", "bytes": 5, "reason": "non_utf8"}
        ]

        excerpt = await client.get(
            f"{base}/source-file",
            params={"path": "data/world1.json"},
            headers=_SOURCE_READER,
        )
        assert excerpt.status_code == 200, excerpt.text
        assert excerpt.json()["lines"] == [
            {"line": 1, "text": _WORLD.decode().rstrip("\n")}
        ]

        search = await client.get(
            f"{base}/source-search",
            params={"pattern": "v3h1-q", "mode": "literal"},
            headers=_SOURCE_READER,
        )
        assert search.status_code == 200, search.text
        found = search.json()
        assert [(m["path"], m["line"]) for m in found["matches"]] == [
            ("data/world1.json", 1)
        ]
        assert found["opaque_skipped"] == 1  # the binary member is never searched

        async with session_maker() as session:
            rows = (
                await session.scalars(
                    select(ArtifactFetchAudit).order_by(ArtifactFetchAudit.seq)
                )
            ).all()
        assert [row.endpoint for row in rows] == [
            "admin.list_generator_source_files",
            "admin.read_generator_source_file",
            "admin.search_generator_source",
        ]
        assert {str(row.agent_id) for row in rows} == {sub_id}
        assert {row.requester_id for row in rows} == {"backroom:test"}
        assert {row.artifact_sha256 for row in rows} == {accepted["source_sha256"]}
        assert (rows[1].detail or {}).get("path") == "data/world1.json"
        assert (rows[2].detail or {}).get("pattern") == "v3h1-q"

    async def test_whole_archive_downloads_for_any_status(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The exact signed archive, chunked, digest- and tree-verified, audited.

        A superseded (or rejected) version is still downloadable: an operator
        judging a miner needs every version, not only the released ones.
        """
        _install(app, session_maker)
        await _open_lane(client)
        archive = _world_archive()
        accepted = await _upload(client, archive)
        sub_id = accepted["submission_id"]
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(sub_id))
            assert row is not None
            row.status = "superseded"
            await session.commit()
        url = f"/api/v1/admin/generator-competition/submissions/{sub_id}/source-archive"

        whole = await client.get(url, headers=_SOURCE_READER)
        assert whole.status_code == 200, whole.text
        payload = whole.json()
        assert base64.b64decode(payload["data_base64"]) == archive
        assert payload["kind"] == "generator_source"
        assert payload["status"] == "superseded"
        assert payload["sha256"] == accepted["source_sha256"]
        assert payload["tree_sha256"] == accepted["tree_sha256"]
        assert payload["tree_sha256_verified"] is True
        assert payload["digest_verified"] is True
        assert payload["next_offset"] is None
        assert payload["filename"] == f"ditto-generator-{sub_id}.tar.gz"

        first = (
            await client.get(url, params={"max_bytes": 100}, headers=_SOURCE_READER)
        ).json()
        assert first["chunk_bytes"] == 100
        assert first["next_offset"] == 100
        rest = (
            await client.get(url, params={"offset": 100}, headers=_SOURCE_READER)
        ).json()
        assert (
            base64.b64decode(first["data_base64"])
            + base64.b64decode(rest["data_base64"])
            == archive
        )
        assert rest["next_offset"] is None

        assert (await client.get(url, headers=_ADMIN)).status_code == 422
        assert (await client.get(url)).status_code == 401
        past_end = await client.get(
            url, params={"offset": len(archive)}, headers=_SOURCE_READER
        )
        assert past_end.status_code == 416

        async with session_maker() as session:
            rows = (
                await session.scalars(
                    select(ArtifactFetchAudit).order_by(ArtifactFetchAudit.seq)
                )
            ).all()
        assert [row.endpoint for row in rows] == [
            "admin.download_generator_source_archive"
        ] * 3
        assert [(row.detail or {}).get("offset") for row in rows] == [0, 0, 100]
        assert {row.requester_id for row in rows} == {"backroom:test"}
        assert {row.artifact_sha256 for row in rows} == {accepted["source_sha256"]}

    async def test_source_reads_are_guarded(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client)
        accepted = await _upload(client, _world_archive())
        sub_id = accepted["submission_id"]
        base = f"/api/v1/admin/generator-competition/submissions/{sub_id}"

        anonymous = await client.get(f"{base}/source-files")
        assert anonymous.status_code == 401
        unattributed = await client.get(f"{base}/source-files", headers=_ADMIN)
        assert unattributed.status_code == 422
        unknown = await client.get(
            f"/api/v1/admin/generator-competition/submissions/{uuid4()}/source-files",
            headers=_SOURCE_READER,
        )
        assert unknown.status_code == 404
        missing = await client.get(
            f"{base}/source-file", params={"path": "nope.go"}, headers=_SOURCE_READER
        )
        assert missing.status_code == 404
        binary = await client.get(
            f"{base}/source-file",
            params={"path": "data/table.bin"},
            headers=_SOURCE_READER,
        )
        assert binary.status_code == 422
        bad_pattern = await client.get(
            f"{base}/source-search", params={"pattern": "("}, headers=_SOURCE_READER
        )
        assert bad_pattern.status_code == 422

        # Stored bytes that no longer match the signed digest are never served.
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, UUID(sub_id))
            assert row is not None
            tampered = bytearray(row.source_bytes)
            tampered[-1] ^= 0xFF
            row.source_bytes = bytes(tampered)
            await session.commit()
        refused = await client.get(f"{base}/source-files", headers=_SOURCE_READER)
        assert refused.status_code == 502
        refused_archive = await client.get(
            f"{base}/source-archive", headers=_SOURCE_READER
        )
        assert refused_archive.status_code == 502
        async with session_maker() as session:
            served = (await session.scalars(select(ArtifactFetchAudit))).all()
        assert served == []  # a refused read leaves no "served" row
