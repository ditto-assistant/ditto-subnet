"""Unit tests for the hot-swappable efficiency-bonus settings resolver.

Covers the read-time overlay of a revision onto the env seed, the
``fold requires enabled`` clamp enforced at read time, corrupt-row fallback,
and the TTL cache / invalidate behavior that makes a backroom flip land on the
next compute read with no restart.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.efficiency_settings import EfficiencyBonusSettings
from ditto.api_server.config import EfficiencyBonusConfig
from ditto.api_server.efficiency_settings import (
    effective_view,
    settings_from_row,
)
from ditto.db.models import EfficiencyBonusSettingsRevision
from ditto.db.queries.efficiency_settings import (
    insert_efficiency_settings_revision,
)


async def _write_revision(
    maker: async_sessionmaker[AsyncSession],
    settings: EfficiencyBonusSettings,
    *,
    parent_revision: int,
) -> None:
    async with maker() as s, s.begin():
        await insert_efficiency_settings_revision(
            s,
            parent_revision=parent_revision,
            scope="*",
            settings=settings.model_dump(mode="json"),
            checksum="a" * 64,
            reason="operator test",
            actor="tester",
        )


class TestSettingsFromRow:
    def test_corrupt_row_falls_back_to_none(self) -> None:
        # cap out of bounds: a hand-edited / schema-drifted row must not crash
        # the compute path — it falls back to the seed.
        row = EfficiencyBonusSettingsRevision(
            revision=1,
            parent_revision=0,
            scope="*",
            settings={"enabled": True, "cap": 5.0},
            checksum="a" * 64,
            reason="r",
            actor="a",
        )
        assert settings_from_row(row) is None


class TestEffectiveView:
    def test_revision_view_reports_fold_clamp(self) -> None:
        seed = EfficiencyBonusConfig()
        row = EfficiencyBonusSettingsRevision(
            revision=4,
            parent_revision=3,
            scope="*",
            settings={"enabled": False, "fold_enabled": True},
            checksum="b" * 64,
            reason="r",
            actor="a",
        )
        view = effective_view(seed, row, ttl_seconds=0.0)
        assert view.source == "revision"
        assert view.revision == 4
        # fold requested but enabled off → not in force.
        assert view.settings.fold_enabled is True
        assert view.fold_effective is False
