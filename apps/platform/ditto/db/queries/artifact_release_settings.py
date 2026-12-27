"""Effective public artifact-release settings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.db.models import ArtifactReleaseSettingsRevision

DEFAULT_ARTIFACT_RELEASE_EMBARGO_HOURS = 48
MIN_ARTIFACT_RELEASE_EMBARGO_HOURS = 6
# The ceiling is a range bound, not a recommendation: 48 hours stays the
# community-agreed operative default, and the extra headroom exists so an
# operator can hold the king's source private for a bounded stretch (a
# disclosure window, an unresolved dispute) without a code change. One year is
# the longest finite window anyone has proposed; past it the honest value is
# `SourceDisclosure.NEVER`, so the range and the terminal option meet with no
# gap between them.
MAX_ARTIFACT_RELEASE_EMBARGO_HOURS = 8760

DEFAULT_ARTIFACT_RELEASE_DISCLOSURE = SourceDisclosure.PUBLIC
"""What the subnet does absent any operator revision.

Public, because that is the status quo every existing submission was made
under. A default of ``never`` would retroactively withhold source that miners
submitted expecting the published release contract.
"""


@dataclass(frozen=True)
class ArtifactReleasePolicy:
    """The effective release policy: whether source is published, and how soon.

    One value, read together. A caller that took only the hours could not tell
    a 48-hour window from a permanent withholding, and every caller is a public
    read path -- so the two fields travel as a unit rather than as two lookups
    a future caller could half-perform.
    """

    disclosure: SourceDisclosure
    embargo_hours: int

    @property
    def releases_publicly(self) -> bool:
        return self.disclosure is SourceDisclosure.PUBLIC


DEFAULT_ARTIFACT_RELEASE_POLICY = ArtifactReleasePolicy(
    disclosure=DEFAULT_ARTIFACT_RELEASE_DISCLOSURE,
    embargo_hours=DEFAULT_ARTIFACT_RELEASE_EMBARGO_HOURS,
)


async def latest_artifact_release_settings(
    session: AsyncSession,
) -> ArtifactReleaseSettingsRevision | None:
    return await session.scalar(
        select(ArtifactReleaseSettingsRevision)
        .order_by(ArtifactReleaseSettingsRevision.revision.desc())
        .limit(1)
    )


async def artifact_release_policy(session: AsyncSession) -> ArtifactReleasePolicy:
    latest = await latest_artifact_release_settings(session)
    if latest is None:
        return DEFAULT_ARTIFACT_RELEASE_POLICY
    return ArtifactReleasePolicy(
        disclosure=SourceDisclosure(latest.disclosure),
        embargo_hours=latest.embargo_hours,
    )


async def artifact_release_policy_as_of(
    session: AsyncSession, *, at: datetime
) -> ArtifactReleasePolicy:
    """The policy that governed public release at ``at``.

    The revision table is append-only, so "what did the subnet publish under,
    back then" is answerable rather than guessable. Every read that serves a
    live decision wants :func:`artifact_release_policy`. This one labels a
    *past* event with the policy of its time. It does not say whether some
    source was already public then: an earlier revision may have released it,
    which :func:`artifact_release_policy_periods` answers.

    Before the first revision the subnet ran on
    :data:`DEFAULT_ARTIFACT_RELEASE_POLICY`, which is what a timestamp older
    than every revision returns.
    """
    revision = await session.scalar(
        select(ArtifactReleaseSettingsRevision)
        .where(ArtifactReleaseSettingsRevision.created_at <= at)
        .order_by(ArtifactReleaseSettingsRevision.revision.desc())
        .limit(1)
    )
    if revision is None:
        return DEFAULT_ARTIFACT_RELEASE_POLICY
    return ArtifactReleasePolicy(
        disclosure=SourceDisclosure(revision.disclosure),
        embargo_hours=revision.embargo_hours,
    )


@dataclass(frozen=True)
class ArtifactReleasePolicyPeriod:
    """One policy and the half-open window ``[start, end)`` it was in force."""

    policy: ArtifactReleasePolicy
    start: datetime | None
    """None for the built-in default, in force before the first revision."""
    end: datetime | None
    """None for the revision in force now."""


async def artifact_release_policy_periods(
    session: AsyncSession,
) -> list[ArtifactReleasePolicyPeriod]:
    """The whole release-policy history, oldest first.

    Uses the rule of :func:`artifact_release_policy_as_of` (the highest
    revision created by a given time), so a revision ends when any later one is
    created. The table is append-only and holds a handful of rows.
    """
    revisions = list(
        await session.scalars(
            select(ArtifactReleaseSettingsRevision).order_by(
                ArtifactReleaseSettingsRevision.revision.desc()
            )
        )
    )
    periods: list[ArtifactReleasePolicyPeriod] = []
    end: datetime | None = None
    for row in revisions:
        start = row.created_at
        if end is None or start < end:
            periods.append(
                ArtifactReleasePolicyPeriod(
                    policy=ArtifactReleasePolicy(
                        disclosure=SourceDisclosure(row.disclosure),
                        embargo_hours=row.embargo_hours,
                    ),
                    start=start,
                    end=end,
                )
            )
            end = start
    periods.append(
        ArtifactReleasePolicyPeriod(
            policy=DEFAULT_ARTIFACT_RELEASE_POLICY, start=None, end=end
        )
    )
    return periods[::-1]
