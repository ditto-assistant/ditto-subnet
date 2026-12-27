"""Periodic signed Merkle checkpoint publisher and chain-anchor stub (SN-521)."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from ditto.db.queries.first_seen_log import (
    checkpoint_to_data,
    publish_first_seen_checkpoint,
)
from ditto.first_seen_log import FirstSeenCheckpointData

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ditto.api_server.config import FirstSeenLogConfig

logger = logging.getLogger(__name__)


def anchor_checkpoint_on_chain(
    checkpoint: FirstSeenCheckpointData, *, enabled: bool
) -> str | None:
    """Stub for optional on-chain checkpoint anchoring (``first_seen_chain_anchor``).

    Default OFF (no-op returning ``None``). Anchoring costs extrinsics and
    requires explicit operator approval and an extrinsic format; when turned on
    before implementation it fails explicitly with :class:`NotImplementedError`.
    """
    if not enabled:
        return None
    raise NotImplementedError(
        "first_seen_chain_anchor is enabled, but on-chain anchoring for "
        f"checkpoint {checkpoint.checkpoint_id} is not implemented; keep "
        "DITTO_FIRST_SEEN_CHAIN_ANCHOR=false until an extrinsic protocol is approved"
    )


class FirstSeenCheckpointPublisher:
    """Background loop that periodically signs and persists Merkle checkpoints.

    Inert (complete no-op, spawns no task) while ``config.enabled`` is False.
    """

    def __init__(
        self,
        *,
        session_maker: async_sessionmaker,
        config: FirstSeenLogConfig,
    ) -> None:
        self._session_maker = session_maker
        self._config = config
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if not self._config.enabled:
            return
        if self._task is None:
            self._task = asyncio.create_task(
                self._run(), name="first-seen-checkpoint-publisher"
            )

    async def aclose(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            await task

    async def tick(self) -> FirstSeenCheckpointData | None:
        """Publish one checkpoint if new entries exist since the last checkpoint."""
        if not self._config.enabled:
            return None
        signer = self._config.build_signer()
        if signer is None:
            raise RuntimeError(
                "first-seen commitment log is enabled without a signing key"
            )
        async with self._session_maker() as session, session.begin():
            row = await publish_first_seen_checkpoint(session, signer=signer)
            if row is None:
                return None
            data = checkpoint_to_data(row)
        if self._config.first_seen_chain_anchor:
            try:
                anchor_checkpoint_on_chain(data, enabled=True)
            except NotImplementedError as exc:
                logger.warning("%s", exc)
        return data

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                published = await self.tick()
                if published is not None:
                    logger.info(
                        "published first-seen checkpoint id=%d tree_size=%d root=%s",
                        published.checkpoint_id,
                        published.tree_size,
                        published.merkle_root[:16],
                    )
            except Exception:
                logger.exception("first-seen checkpoint publisher tick failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=float(self._config.checkpoint_interval_seconds),
                )
            except TimeoutError:
                continue
