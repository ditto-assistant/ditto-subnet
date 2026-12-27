"""ChainClient: async context manager wrapping Pylon and substrate-interface."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, urlsplit

from ditto.chain.errors import (
    ChainAuthError,
    ChainConnectionError,
    ChainEmissionReceiptUnavailable,
    ChainError,
    ChainTimeoutError,
    ChainTreasuryActivationReadError,
    ChainTreasuryReadTimeoutError,
    ExtrinsicNotFoundError,
)
from ditto.chain.header_rpc import header_substrate
from ditto.chain.models import (
    BlockInfo,
    ChainConfig,
    ChainEpoch,
    ChainMinerEarning,
    ChainMinerEmissionReceipt,
    ChainRegistration,
    ChainRegistrations,
    ChainWeight,
    ChainWeightsSnapshot,
    ChainWeightVector,
    EpochSchedule,
    ExtrinsicInfo,
    HotkeyCommitment,
    HotkeyRegistration,
    NeuronInfo,
    NeuronSnapshot,
    RegistrationChange,
    RegistrationFreshness,
    _call_args_to_dict,
)
from ditto.chain.treasury_read_trace import TreasuryReadTrace
from ditto.chain.treasury_runtime_cache import TreasuryRuntimeCache
from ditto_screening_protocol.treasury import TreasuryEmissionPolicy, TreasuryLedgerPin
from ditto_screening_protocol.treasury_identity import read_finalized_collector_pin

if TYPE_CHECKING:
    from types import TracebackType

    from pylon_client.artanis import AsyncPylonClient

    from ditto.api_models.treasury_ingress import TreasuryReceiptSelector
    from ditto.api_models.treasury_movement import TreasuryMovementSelector
    from ditto.chain.runtime_interface_report import RuntimeInterfaceReport
    from ditto.chain.treasury_receipts import TreasuryChainProof

logger = logging.getLogger(__name__)

_RECENT_NEURONS_CACHE_TTL_SECONDS = 12.0

# Pylon re-reads the metagraph every 90 blocks (its soft limit of 100 less a
# 10-block lead). A snapshot further behind the finalized head than this has
# fallen out of that cycle, so registrations are re-read from chain storage
# rather than waiting for a refresh that may keep reading a lagging node.
SNAPSHOT_LAG_RECONCILE_BLOCKS = 120

# A provider whose finalized block is older than this is behind the chain
# itself: its storage cannot prove a hotkey unregistered while another
# provider may be current.
_CHAIN_HEAD_MAX_AGE_SECONDS = 120.0


# --- Substrate WebSocket URLs (used only for the Pylon events gap) ---

_FINNEY_WS_URL = "wss://entrypoint-finney.opentensor.ai:443"
_TEST_WS_URL = "wss://test.finney.opentensor.ai:443"
_LOCAL_WS_URL = "ws://127.0.0.1:9944"

# --- substrate ``System.Events`` identifiers we filter on ---

_APPLY_EXTRINSIC_PHASE = "ApplyExtrinsic"
_SYSTEM_MODULE = "System"
_EXTRINSIC_SUCCESS_EVENT = "ExtrinsicSuccess"
_EXTRINSIC_FAILED_EVENT = "ExtrinsicFailed"

# --- substrate storage identifiers for payment-verifier reads ---

_SUBTENSOR_MODULE = "SubtensorModule"
_OWNER_STORAGE = "Owner"
_SUBNET_OWNER_HOTKEY_STORAGE = "SubnetOwnerHotkey"
_KEYS_STORAGE = "Keys"
_WEIGHTS_STORAGE = "Weights"
_COMMITMENTS_MODULE = "Commitments"
_COMMITMENT_OF_STORAGE = "CommitmentOf"
_TIMESTAMP_MODULE = "Timestamp"
_TIMESTAMP_NOW_STORAGE = "Now"

# --- substrate storage identifiers for the subnet's tempo position ---

_TEMPO_STORAGE = "Tempo"
# The chain's own misspelling. This is the block the subnet's last epoch tick
# ran at; reading it keeps the countdown's phase tied to what the chain
# actually did, rather than to a reimplementation of Subtensor's epoch
# predicate that a runtime upgrade could silently invalidate.
_LAST_STEP_STORAGE = "LastMechansimStepBlock"
_BLOCKS_SINCE_STEP_STORAGE = "BlocksSinceLastStep"
_COMMIT_REVEAL_ENABLED_STORAGE = "CommitRevealWeightsEnabled"
_REVEAL_PERIOD_STORAGE = "RevealPeriodEpochs"
_WEIGHTS_RATE_LIMIT_STORAGE = "WeightsSetRateLimit"
# Stateful epoch scheduler storage, keyed by netuid; the pinned ledger's clock.
_LAST_EPOCH_BLOCK_STORAGE = "LastEpochBlock"
_PENDING_EPOCH_AT_STORAGE = "PendingEpochAt"
_SUBNET_EPOCH_INDEX_STORAGE = "SubnetEpochIndex"


def _treasury_substrate(
    url: str, *, runtime_cache: TreasuryRuntimeCache | None = None
) -> Any:
    """Bind SDK startup metadata and treasury reads to one finalized snapshot.

    The SDK otherwise starts metadata initialization at the best head before
    our finalized reads arrive, which can initialize the same runtime twice.
    This snapshot belongs only to this connection. Storage, identity, and
    permissions are still queried anew, at their explicitly supplied hashes.
    """
    from async_substrate_interface import AsyncSubstrateInterface

    class FinalizedTreasurySubstrate(AsyncSubstrateInterface):
        def __init__(self) -> None:
            super().__init__(url=url)
            self._treasury_finalized_head: str | None = None

        async def get_chain_head(self) -> str:
            return await self.get_chain_finalised_head()

        async def get_chain_finalised_head(self) -> str:
            if self._treasury_finalized_head is None:
                self._treasury_finalized_head = await super().get_chain_finalised_head()
            return self._treasury_finalized_head

        async def get_runtime_for_version(
            self, runtime_version: int, block_hash: str | None = None
        ) -> Any:
            if runtime_cache is None:
                return await super().get_runtime_for_version(
                    runtime_version, block_hash
                )
            # init_runtime has freshly resolved the applicable specVersion at
            # this connection's finalized snapshot, using the SDK's parent-state
            # upgrade boundary. Genesis is also read on this new connection.
            genesis = await self.get_block_hash(0)
            if not isinstance(genesis, str) or not genesis:
                raise ChainConnectionError("treasury runtime genesis unavailable")
            load = super().get_runtime_for_version
            runtime = await runtime_cache.get(
                url,
                genesis,
                runtime_version,
                lambda: load(runtime_version, block_hash),
            )
            # The SDK's block mappings and last_used remain connection-local.
            self.runtime_cache.add_item(
                runtime=runtime,
                block_hash=block_hash,
                runtime_version=runtime_version,
            )
            return runtime

    return FinalizedTreasurySubstrate()


class ChainClient:
    """Async context manager wrapping Pylon for chain access.

    Holds an :class:`AsyncPylonClient` for the duration of the ``async with``
    block. Two consumer processes in the Ditto codebase:

    - **API server** (open-access mode): reads neurons, blocks, extrinsics,
      events. Does not write. Used by ``ditto.api.payment_verifier``,
      ``ditto.api.loops``, and the request handlers under
      ``ditto.api.endpoints``.
    - **Validator daemon** (identity mode): same read surface plus
      :meth:`put_weights` for weight emission. Identity is mandatory because
      ``put_weights`` is an identity-only endpoint.

    ``ditto.miner_cli`` is NOT a consumer - it uses raw bittensor SDK
    directly per the locked architecture exception.

    Extrinsic success / failure detection is the one Pylon gap: Pylon's
    ``Extrinsic`` response carries the call data but no ``ExtrinsicSuccess``
    /``ExtrinsicFailed`` event status, and the block hash needed to read
    events is not in the response either. :meth:`check_extrinsic_success`
    fills the gap via a small ``async-substrate-interface`` read, but the
    caller must supply the block hash (typically obtained from extrinsic
    finalisation on the submitter side).

    Usage:
        async with ChainClient(config) as client:
            block = await client.get_latest_block()
            ext = await client.get_extrinsic(block.number, 0)
            ok = await client.check_extrinsic_success(block.hash, 0)
    """

    def __init__(self, config: ChainConfig) -> None:
        """Store the config; the underlying Pylon client is built in ``__aenter__``."""
        self._config = config
        self._pylon: AsyncPylonClient | None = None
        self._recent_neurons_lock = asyncio.Lock()
        self._recent_neurons_cache: dict[int, tuple[float, NeuronSnapshot]] = {}
        self._recent_neurons_flights: dict[int, asyncio.Task[NeuronSnapshot]] = {}
        # Registrations read from chain storage, newest per netuid. They replace
        # a snapshot's uid/hotkey/coldkey until Pylon catches up to their block.
        self._chain_registrations_lock = asyncio.Lock()
        self._chain_registrations: dict[int, tuple[float, ChainRegistrations]] = {}
        self._chain_registration_flights: dict[
            int, asyncio.Task[ChainRegistrations]
        ] = {}
        self._metagraph_lag_checks: dict[int, asyncio.Task[None]] = {}
        self._metagraph_lag_checked_at: dict[int, float] = {}
        self._clock = time.monotonic
        self._wall_clock = time.time

    def _new_treasury_substrate(
        self, *, archive: bool = False, url: str | None = None
    ) -> Any:
        cache = getattr(self, "_treasury_runtime_cache", None)
        if cache is None:
            cache = self._treasury_runtime_cache = TreasuryRuntimeCache()
        # Use the same configured/archive transport order as finalized receipt
        # reads. The public live entrypoint can refuse websocket handshakes with
        # HTTP 429 while these existing providers still serve current finalized
        # identity and permission evidence. This selects transport only: each
        # request retains its exact-hash reads, genesis/identity validation and
        # existing eight-second windows; no observed authority is cached.
        # Epoch scheduling passes each provider of its own failover order.
        if url is None:
            url = (
                self._historical_substrate_urls()[0]
                if archive
                else self._live_substrate_urls()[0]
            )
        return _treasury_substrate(url, runtime_cache=cache)

    async def __aenter__(self) -> ChainClient:
        """Open the underlying Pylon client connection."""
        from pylon_client.artanis import AsyncConfig, AsyncPylonClient

        kwargs: dict[str, str] = {"address": self._config.pylon_url}
        if self._config.open_access_token:
            kwargs["open_access_token"] = self._config.open_access_token
        if self._config.identity_name and self._config.identity_token:
            kwargs["identity_name"] = self._config.identity_name
            kwargs["identity_token"] = self._config.identity_token

        try:
            self._pylon = AsyncPylonClient(AsyncConfig(**kwargs))
            await self._pylon.__aenter__()
        except Exception as e:
            raise ChainConnectionError(
                f"failed to connect to Pylon at {self._config.pylon_url}: {e}"
            ) from e
        logger.info(
            f"ChainClient connected to Pylon at {self._config.pylon_url} "
            f"(netuid={self._config.netuid})"
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the underlying Pylon client."""
        flights = (
            *self._recent_neurons_flights.values(),
            *self._chain_registration_flights.values(),
            *self._metagraph_lag_checks.values(),
        )
        for flight in flights:
            flight.cancel()
        if flights:
            await asyncio.gather(*flights, return_exceptions=True)
        self._recent_neurons_flights.clear()
        self._recent_neurons_cache.clear()
        self._chain_registration_flights.clear()
        self._chain_registrations.clear()
        self._metagraph_lag_checks.clear()
        self._metagraph_lag_checked_at.clear()
        if self._pylon is not None:
            await self._pylon.__aexit__(exc_type, exc, tb)
            self._pylon = None

    def _ensure_pylon(self) -> AsyncPylonClient:
        """Return the active Pylon client; raise if used outside ``async with``."""
        if self._pylon is None:
            raise RuntimeError("ChainClient used outside its async context manager")
        return self._pylon

    # --- Neuron discovery ---

    async def get_recent_neurons(self, netuid: int) -> list[NeuronInfo]:
        """Fetch the subnet's current neurons.

        Pylon's cached recent-neurons snapshot, with each uid's hotkey and
        coldkey taken from a newer chain-storage read when one is held (see
        :meth:`get_neuron_snapshot`).

        Args:
            netuid: Subnet netuid to fetch.

        Returns:
            One :class:`NeuronInfo` per registered neuron on the subnet.

        Raises:
            ChainConnectionError: When Pylon is unreachable or returns an error.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        return list((await self.get_neuron_snapshot(netuid)).neurons)

    async def get_neuron_snapshot(self, netuid: int) -> NeuronSnapshot:
        """Pylon's recent-neurons snapshot and the chain block it describes.

        Pylon re-reads the metagraph on its own schedule over one long-lived
        node connection and ages the cache by when it wrote it, so a refresh
        that reads a lagging node is served as fresh: a re-registered uid can
        keep its previous hotkey for hours. The snapshot's block is therefore
        compared with a fresh finalized head (see
        :attr:`ChainConfig.metagraph_lag_check_seconds`), and registrations
        read from chain storage at a newer block replace the snapshot's.

        Raises:
            ChainConnectionError: When Pylon is unreachable or returns an error.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        snapshot = await self._pylon_neuron_snapshot(netuid)
        self._schedule_metagraph_lag_check(netuid, snapshot.block)
        cached = self._chain_registrations.get(netuid)
        return snapshot.with_registrations(cached[1] if cached else None)

    async def _pylon_neuron_snapshot(self, netuid: int) -> NeuronSnapshot:
        """Pylon's recent-neurons snapshot, shared for one block."""
        self._ensure_pylon()
        now = self._clock()
        async with self._recent_neurons_lock:
            cached = self._recent_neurons_cache.get(netuid)
            if (
                cached is not None
                and now - cached[0] < _RECENT_NEURONS_CACHE_TTL_SECONDS
            ):
                return cached[1]

            flight = self._recent_neurons_flights.get(netuid)
            if flight is None:
                flight = asyncio.create_task(
                    self._refresh_recent_neurons(netuid),
                    name=f"pylon-recent-neurons-{netuid}",
                )
                self._recent_neurons_flights[netuid] = flight

        # A disconnected request must not cancel the shared Pylon refresh for
        # every other waiter. The Pylon client retains its own request timeout.
        return await asyncio.shield(flight)

    async def _refresh_recent_neurons(self, netuid: int) -> NeuronSnapshot:
        """Fetch and translate one shared recent-neurons snapshot."""
        pylon = self._ensure_pylon()
        try:
            try:
                response = await pylon.v1.open_access.get_recent_neurons(netuid)
            except Exception as e:
                raise _translate_pylon_error(
                    e, f"get_recent_neurons(netuid={netuid})"
                ) from e
            block = int(response.block.number)
            snapshot = NeuronSnapshot(
                block=block,
                neurons=tuple(
                    NeuronInfo.from_pylon(neuron, hotkey=hotkey)
                    for hotkey, neuron in response.neurons.items()
                ),
                observed_at=datetime.now(UTC),
                registrations_block=block,
            )
            async with self._recent_neurons_lock:
                self._recent_neurons_cache[netuid] = (self._clock(), snapshot)
            return snapshot
        finally:
            async with self._recent_neurons_lock:
                current = asyncio.current_task()
                if self._recent_neurons_flights.get(netuid) is current:
                    self._recent_neurons_flights.pop(netuid, None)

    async def get_hotkey_registration(
        self, hotkey: str, netuid: int, *, confirm_absence: bool = True
    ) -> HotkeyRegistration:
        """Return whether ``hotkey`` is registered on ``netuid``, with evidence.

        The metagraph snapshot answers for a hotkey it contains. A hotkey it
        lacks is looked up in chain storage at a fresh finalized head before
        it is reported unregistered, because the snapshot can trail the chain
        by far more than Pylon's refresh interval. That read is shared for one
        block and also replaces every re-registered uid in what other
        consumers see. ``confirm_absence=False`` answers from the snapshot
        alone, for callers that have not authenticated the hotkey.

        Raises:
            ChainConnectionError: When Pylon, or every chain provider needed
                to confirm an absence, is unreachable.
            ChainTimeoutError: When those reads time out.
        """
        snapshot = await self.get_neuron_snapshot(netuid)
        neuron = snapshot.neuron(hotkey)
        if neuron is not None or not confirm_absence:
            return HotkeyRegistration(
                hotkey=hotkey,
                netuid=netuid,
                uid=None if neuron is None else neuron.uid,
                coldkey=None if neuron is None else neuron.coldkey,
                snapshot_block=snapshot.block,
            )
        chain = await self._fresh_chain_registrations(netuid)
        # A read no newer than what the snapshot already reflects cannot
        # contradict it: a hotkey it still lists has since been replaced.
        entry = (
            chain.lookup(hotkey) if chain.block > snapshot.registrations_block else None
        )
        if entry is not None:
            lag = chain.block - snapshot.block
            logger.log(
                logging.WARNING
                if lag > SNAPSHOT_LAG_RECONCILE_BLOCKS
                else logging.INFO,
                "hotkey %s holds uid %s on netuid=%s at block %s but is absent "
                "from Pylon's recent-neurons snapshot at block %s (%s blocks behind)",
                hotkey,
                entry.uid,
                netuid,
                chain.block,
                snapshot.block,
                lag,
            )
        return HotkeyRegistration(
            hotkey=hotkey,
            netuid=netuid,
            uid=None if entry is None else entry.uid,
            coldkey=None if entry is None else entry.coldkey,
            snapshot_block=snapshot.block,
            chain_block=chain.block,
        )

    async def is_registered(self, hotkey: str, netuid: int) -> bool:
        """Return ``True`` iff ``hotkey`` is registered on ``netuid``.

        See :meth:`get_hotkey_registration`: a snapshot miss is confirmed in
        chain storage before this returns ``False``.

        Raises:
            ChainConnectionError: When Pylon or the chain is unreachable.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        return (await self.get_hotkey_registration(hotkey, netuid)).registered

    async def get_registered_coldkey(self, hotkey: str, netuid: int) -> str | None:
        """Return the current coldkey owner when ``hotkey`` is registered.

        Same answer as :meth:`is_registered`, so pre-payment policy checks can
        bind to ownership without trusting a miner-supplied coldkey.
        """
        return (await self.get_hotkey_registration(hotkey, netuid)).coldkey

    async def get_registration_freshness(self, netuid: int) -> RegistrationFreshness:
        """Pylon's snapshot height against a fresh finalized head, for operators.

        Reads Pylon's cached snapshot and one finalized header; never triggers
        a chain-storage registration read. A failed header read is reported
        rather than raised so the snapshot's own height stays visible.
        """
        snapshot = await self._pylon_neuron_snapshot(netuid)
        try:
            finalized_block: int | None = (await self.get_finalized_block()).number
            finalized_block_error = None
        except ChainError as e:
            finalized_block = None
            finalized_block_error = self._safe_rpc_error(e)[:300]
        cached = self._chain_registrations.get(netuid)
        chain = cached[1] if cached else None
        serving = snapshot.with_registrations(chain)
        pylon_hotkeys = {n.uid: n.hotkey for n in snapshot.neurons}
        serving_hotkeys = {n.uid: n.hotkey for n in serving.neurons}
        changes = tuple(
            RegistrationChange(
                uid=uid,
                pylon_hotkey=pylon_hotkeys.get(uid),
                chain_hotkey=serving_hotkeys.get(uid),
            )
            for uid in sorted(pylon_hotkeys.keys() | serving_hotkeys.keys())
            if pylon_hotkeys.get(uid) != serving_hotkeys.get(uid)
        )
        return RegistrationFreshness(
            netuid=netuid,
            snapshot_block=snapshot.block,
            snapshot_observed_at=snapshot.observed_at,
            finalized_block=finalized_block,
            finalized_block_error=finalized_block_error,
            chain_registrations=chain,
            serving_registrations_block=serving.registrations_block,
            changes=changes,
        )

    def _schedule_metagraph_lag_check(self, netuid: int, snapshot_block: int) -> None:
        """Start a background height check when one is due; never delays a read."""
        interval = self._config.metagraph_lag_check_seconds
        if interval is None or netuid in self._metagraph_lag_checks:
            return
        now = self._clock()
        checked_at = self._metagraph_lag_checked_at.get(netuid)
        if checked_at is not None and now - checked_at < interval:
            return
        self._metagraph_lag_checked_at[netuid] = now
        task = asyncio.create_task(
            self._check_metagraph_lag(netuid, snapshot_block),
            name=f"metagraph-lag-check-{netuid}",
        )
        self._metagraph_lag_checks[netuid] = task

        def _forget(done: asyncio.Task[None]) -> None:
            if self._metagraph_lag_checks.get(netuid) is done:
                del self._metagraph_lag_checks[netuid]

        task.add_done_callback(_forget)

    async def _check_metagraph_lag(self, netuid: int, snapshot_block: int) -> None:
        """Re-read registrations from chain storage when the snapshot trails."""
        try:
            head = await self.get_finalized_block()
            cached = self._chain_registrations.get(netuid)
            current = max(snapshot_block, cached[1].block if cached else 0)
            if head.number - current <= SNAPSHOT_LAG_RECONCILE_BLOCKS:
                return
            logger.warning(
                "Pylon recent-neurons snapshot for netuid=%s is at block %s, "
                "%s blocks behind finalized block %s; reading registrations "
                "from chain storage",
                netuid,
                snapshot_block,
                head.number - snapshot_block,
                head.number,
            )
            await self._fresh_chain_registrations(netuid)
        except Exception as e:  # noqa: BLE001 - a background check must not surface
            logger.warning(
                "metagraph lag check for netuid=%s failed: %s",
                netuid,
                self._safe_rpc_error(e),
            )

    async def _fresh_chain_registrations(self, netuid: int) -> ChainRegistrations:
        """Chain-storage registrations no older than one block, shared."""
        now = self._clock()
        async with self._chain_registrations_lock:
            cached = self._chain_registrations.get(netuid)
            if (
                cached is not None
                and now - cached[0] < _RECENT_NEURONS_CACHE_TTL_SECONDS
            ):
                return cached[1]
            flight = self._chain_registration_flights.get(netuid)
            if flight is None:
                flight = asyncio.create_task(
                    self._refresh_chain_registrations(netuid),
                    name=f"chain-registrations-{netuid}",
                )
                self._chain_registration_flights[netuid] = flight
        # Shielded for the same reason as the Pylon refresh: one caller's
        # disconnect must not cancel the read every other waiter shares.
        return await asyncio.shield(flight)

    async def _refresh_chain_registrations(self, netuid: int) -> ChainRegistrations:
        """Read registrations once and keep the newest read seen."""
        try:
            chain = await self.read_chain_registrations(netuid)
            async with self._chain_registrations_lock:
                cached = self._chain_registrations.get(netuid)
                # A provider behind an earlier read must not roll it back.
                if cached is None or chain.block >= cached[1].block:
                    self._chain_registrations[netuid] = (self._clock(), chain)
                else:
                    chain = cached[1]
            return chain
        finally:
            async with self._chain_registrations_lock:
                current = asyncio.current_task()
                if self._chain_registration_flights.get(netuid) is current:
                    self._chain_registration_flights.pop(netuid, None)

    async def read_chain_registrations(self, netuid: int) -> ChainRegistrations:
        """Read every uid's hotkey and owner coldkey at a fresh finalized head.

        One ``Keys`` map and one batched ``Owner`` read at a single finalized
        block hash, on a new connection to each provider in the epoch
        schedule's order. A provider whose finalized block is more than two
        minutes old, or whose block time cannot be read, is not shown current
        and is passed over; when no provider that answered is current, the
        newest answer is returned.

        Raises:
            ChainConnectionError: When no provider returned a registration map.
            ChainTimeoutError: When every provider timed out.
        """
        failures: list[tuple[str, Exception]] = []
        behind: ChainRegistrations | None = None
        urls = tuple(
            dict.fromkeys((*self._historical_substrate_urls(), self._substrate_url()))
        )
        for url in urls:
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with asyncio.timeout(self._config.archive_rpc_timeout_seconds):
                    chain = await self._read_chain_registrations_from(
                        url, provider, netuid
                    )
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "chain registration read failed provider=%s error=%s",
                    provider,
                    self._safe_rpc_error(error),
                )
                continue
            age = chain.head_age_seconds(self._wall_clock())
            if age is not None and age <= _CHAIN_HEAD_MAX_AGE_SECONDS:
                return chain
            if age is None:
                logger.warning(
                    "chain registration read provider=%s gave no block time; "
                    "finalized block %s cannot be shown current",
                    provider,
                    chain.block,
                )
            else:
                logger.warning(
                    "chain registration read provider=%s is behind: finalized "
                    "block %s is %.0fs old",
                    provider,
                    chain.block,
                    age,
                )
            if behind is None or chain.block > behind.block:
                behind = chain
        if behind is not None:
            return behind
        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if failures and all(
            isinstance(error, (TimeoutError, ChainTimeoutError))
            for _, error in failures
        ):
            raise ChainTimeoutError(
                f"read_chain_registrations({netuid}) timed out: {summary}"
            )
        raise ChainConnectionError(
            f"read_chain_registrations({netuid}) failed: {summary}"
        )

    async def _read_chain_registrations_from(
        self, url: str, provider: str, netuid: int
    ) -> ChainRegistrations:
        """Read one provider's registrations at its own finalized head."""
        async with self._new_treasury_substrate(url=url) as substrate:
            block_hash = await substrate.get_chain_finalised_head()
            header = await substrate.get_block_header(block_hash=block_hash)
            block = _block_number_from_header(header)
            block_timestamp = await self._read_block_timestamp(substrate, block_hash)
            key_map = await substrate.query_map(
                module=_SUBTENSOR_MODULE,
                storage_function=_KEYS_STORAGE,
                params=[netuid],
                block_hash=block_hash,
                fully_exhaust=True,
            )
            hotkeys = sorted(
                [(int(uid), str(hotkey)) async for uid, hotkey in key_map if hotkey]
            )
            if not hotkeys:
                # An empty map is a wrong netuid or a failed read, never proof
                # that no hotkey is registered.
                raise ChainConnectionError(
                    f"no registrations for netuid={netuid} at block {block}"
                )
            storage_keys = [
                await substrate.create_storage_key(
                    _SUBTENSOR_MODULE, _OWNER_STORAGE, [hotkey], block_hash
                )
                for _, hotkey in hotkeys
            ]
            owners = {
                key.to_hex(): _unwrap_substrate_value(value)
                for key, value in await substrate.query_multi(
                    storage_keys, block_hash=block_hash
                )
            }
        # Every registered hotkey has an owner. A missing one is a partial
        # read, and an empty coldkey would merge unrelated owners downstream.
        missing = sum(1 for key in storage_keys if not owners.get(key.to_hex()))
        if missing:
            raise ChainConnectionError(
                f"owner read missing {missing} of {len(hotkeys)} hotkeys for "
                f"netuid={netuid} at block {block}"
            )
        return ChainRegistrations(
            netuid=netuid,
            block=block,
            block_timestamp=block_timestamp,
            provider=provider,
            observed_at=datetime.now(UTC),
            registrations=tuple(
                ChainRegistration(
                    uid=uid, hotkey=hotkey, coldkey=str(owners[key.to_hex()])
                )
                for (uid, hotkey), key in zip(hotkeys, storage_keys, strict=True)
            ),
        )

    # --- Block + extrinsic reads ---

    async def get_latest_block(self) -> BlockInfo:
        """Fetch the most recent block info from Pylon.

        Wraps Pylon's ``get_latest_block_info`` which returns a
        ``BlockInfoBag`` (number + hash + timestamp).

        Raises:
            ChainConnectionError: When Pylon is unreachable or returns an error.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        pylon = self._ensure_pylon()
        try:
            response = await pylon.v1.open_access.get_latest_block_info()
        except Exception as e:
            raise _translate_pylon_error(e, "get_latest_block_info") from e
        return BlockInfo.from_pylon(response)

    async def get_extrinsic(
        self, block_number: int, extrinsic_index: int
    ) -> ExtrinsicInfo:
        """Fetch an extrinsic by ``(block_number, extrinsic_index)``.

        The returned :class:`ExtrinsicInfo` has ``succeeded=None``. Pylon's
        response does not include the block hash, so success-event lookup
        cannot be performed from this call alone. Callers that hold the
        block hash should call :meth:`check_extrinsic_success` separately
        and replace ``succeeded`` on a new :class:`ExtrinsicInfo` if needed.

        Args:
            block_number: Block number containing the extrinsic.
            extrinsic_index: Zero-based index of the extrinsic within the block.

        Returns:
            :class:`ExtrinsicInfo` populated from Pylon's response with
            ``succeeded=None``.

        Raises:
            ExtrinsicNotFoundError: When no extrinsic exists at the index.
            ChainConnectionError: When Pylon is unreachable or returns an error.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        pylon = self._ensure_pylon()
        try:
            response = await pylon.v1.open_access.get_extrinsic(
                block_number, extrinsic_index
            )
        except Exception as e:
            raise _translate_pylon_error(
                e,
                f"get_extrinsic(block={block_number}, idx={extrinsic_index})",
            ) from e
        return ExtrinsicInfo.from_pylon(response)

    async def get_extrinsic_at_block_hash(
        self, block_number: int, block_hash: str, extrinsic_index: int
    ) -> ExtrinsicInfo:
        """Read one extrinsic from the archive providers by its block hash.

        Pylon's :meth:`get_extrinsic` is a single backend. When it lags the
        chain head, or no longer serves an older block body, it answers
        not-found for a payment that executed (SN-455). This read uses the
        archive providers, which already serve every other payment check, so
        a confirmed extrinsic is reported missing only when an archive that
        holds the block has no extrinsic at ``extrinsic_index``.

        Args:
            block_number: Block number, copied onto the returned info.
            block_hash: Canonical hash of that block, already bound to
                ``block_number`` by the caller.
            extrinsic_index: Zero-based index of the extrinsic within the block.

        Raises:
            ExtrinsicNotFoundError: When an archive returned the block and it
                has no extrinsic at ``extrinsic_index``.
            ChainTimeoutError: When every archive provider timed out.
            ChainConnectionError: When no archive provider returned the block.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        failures: list[tuple[str, Exception]] = []
        for url in self._historical_substrate_urls():
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with asyncio.timeout(self._config.archive_rpc_timeout_seconds):
                    async with AsyncSubstrateInterface(url=url) as substrate:
                        block = await substrate.get_block(block_hash=block_hash)
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "archive extrinsic read failed provider=%s block=%s error=%s",
                    provider,
                    block_hash,
                    self._safe_rpc_error(error),
                )
                continue
            extrinsics = (block or {}).get("extrinsics")
            # Every canonical block carries at least the timestamp inherent, so
            # an empty body is a bad provider answer, not proof of absence.
            if not extrinsics:
                failures.append((provider, RuntimeError("block body unavailable")))
                continue
            if not 0 <= extrinsic_index < len(extrinsics):
                raise ExtrinsicNotFoundError(
                    f"block {block_hash} has {len(extrinsics)} extrinsics; "
                    f"index {extrinsic_index} does not exist"
                )
            return _extrinsic_info_from_substrate(
                extrinsics[extrinsic_index], block_number, extrinsic_index
            )

        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if failures and all(isinstance(error, TimeoutError) for _, error in failures):
            raise ChainTimeoutError(
                f"get_extrinsic_at_block_hash({block_hash}) timed out: {summary}"
            )
        raise ChainConnectionError(
            f"get_extrinsic_at_block_hash({block_hash}) failed: "
            f"{summary or 'no archive endpoint configured'}"
        )

    async def get_block_extrinsics(
        self, block_number: int, block_hash: str
    ) -> list[ExtrinsicInfo]:
        """Read every extrinsic in ``block_hash`` from Substrate archive/live RPC."""
        from async_substrate_interface import AsyncSubstrateInterface

        failures: list[tuple[str, Exception]] = []
        urls = tuple(
            dict.fromkeys((*self._historical_substrate_urls(), self._substrate_url()))
        )
        for url in urls:
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with asyncio.timeout(self._config.archive_rpc_timeout_seconds):
                    async with AsyncSubstrateInterface(url=url) as substrate:
                        block = await substrate.get_block(block_hash=block_hash)
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "block extrinsics read failed provider=%s block=%s error=%s",
                    provider,
                    block_hash,
                    self._safe_rpc_error(error),
                )
                continue
            extrinsics = (block or {}).get("extrinsics")
            if not extrinsics:
                failures.append((provider, RuntimeError("block body unavailable")))
                continue
            return [
                _extrinsic_info_from_substrate(raw, block_number, index)
                for index, raw in enumerate(extrinsics)
            ]

        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if failures and all(isinstance(error, TimeoutError) for _, error in failures):
            raise ChainTimeoutError(
                f"get_block_extrinsics({block_hash}) timed out: {summary}"
            )
        raise ChainConnectionError(
            f"get_block_extrinsics({block_hash}) failed: "
            f"{summary or 'no archive endpoint configured'}"
        )

    async def get_block_hash(self, block_number: int) -> str:
        """Resolve the canonical hash for ``block_number`` from Substrate.

        Payment proofs carry both identifiers because Pylon reads extrinsics by
        number while historical events and storage are read by hash. Callers
        must bind the pair before combining those two data sources.

        Tries the archive providers before the public live entrypoint, which
        refuses websocket handshakes with HTTP 429 under load; every upload
        payment proof passes through here, so one rate-limited endpoint must
        not 503 every upload. Not-found is reported only when every provider
        answered and none knows the height.
        """
        failures: list[tuple[str, Exception]] = []
        urls = tuple(
            dict.fromkeys((*self._historical_substrate_urls(), self._substrate_url()))
        )
        for url in urls:
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with (
                    asyncio.timeout(self._config.archive_rpc_timeout_seconds),
                    header_substrate(url) as substrate,
                ):
                    block_hash = await substrate.get_block_hash(block_number)
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "block hash read failed provider=%s block=%s error=%s",
                    provider,
                    block_number,
                    self._safe_rpc_error(error),
                )
                continue
            if block_hash:
                return str(block_hash).lower()

        if not failures:
            raise ExtrinsicNotFoundError(
                f"no block hash found for block number {block_number}"
            )
        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if all(isinstance(error, TimeoutError) for _, error in failures):
            raise ChainTimeoutError(
                f"get_block_hash({block_number}) timed out: {summary}"
            )
        raise ChainConnectionError(f"get_block_hash({block_number}) failed: {summary}")

    @asynccontextmanager
    async def _treasury_reader(self, *, setters: bool = False):
        trace = TreasuryReadTrace(setters=setters)
        try:
            async with (
                asyncio.timeout(8),
                self._new_treasury_substrate(archive=True) as substrate,
            ):
                trace.client = substrate
                yield trace
                trace.step = "connection_close"
        except TimeoutError as error:
            raise ChainTreasuryReadTimeoutError(trace.step) from error

    async def get_treasury_collector_pin(
        self, policy: TreasuryEmissionPolicy, *, first_block: int, pinned_block: int
    ) -> TreasuryLedgerPin:
        """Read finalized shadow evidence only; never access a wallet or signer."""
        try:
            async with self._treasury_reader() as substrate:
                return await read_finalized_collector_pin(
                    substrate,
                    policy,
                    first_block=first_block,
                    pinned_block=pinned_block,
                )
        except ValueError:
            raise
        except ChainTreasuryReadTimeoutError:
            raise
        except TimeoutError as error:
            raise ChainTimeoutError(
                "finalized treasury identity read timed out"
            ) from error
        except Exception as error:
            raise ChainConnectionError(
                "finalized treasury identity unavailable"
            ) from error

    async def get_treasury_weight_setters(
        self, policy: TreasuryEmissionPolicy, *, block_hash: str
    ) -> tuple[str, ...]:
        from ditto_screening_protocol.treasury_identity import (
            read_finalized_weight_setters,
        )

        async with self._treasury_reader(setters=True) as substrate:
            return await read_finalized_weight_setters(
                substrate, policy, block_hash=block_hash
            )

    async def get_treasury_dispatch_observation(self, policy: TreasuryEmissionPolicy):
        from ditto_screening_protocol.treasury_identity import (
            read_treasury_dispatch_observation,
        )

        async with self._treasury_reader() as substrate:
            return await read_treasury_dispatch_observation(substrate, policy)

    async def get_treasury_managed_weight_setters(
        self,
        policy: TreasuryEmissionPolicy,
        *,
        block_hash: str,
        managed_hotkeys: tuple[str, ...],
    ):
        from ditto_screening_protocol.treasury_identity import (
            read_finalized_managed_weight_setters,
        )

        async with self._treasury_reader(setters=True) as substrate:
            return await read_finalized_managed_weight_setters(
                substrate,
                policy,
                block_hash=block_hash,
                managed_hotkeys=managed_hotkeys,
            )

    async def get_treasury_activation_observation(self, policy: TreasuryEmissionPolicy):
        observed, keys, _ = await self._treasury_activation_observation(policy)
        return observed, keys

    async def get_treasury_managed_activation_observation(
        self, policy: TreasuryEmissionPolicy, *, managed_hotkeys: tuple[str, ...]
    ):
        from ditto_screening_protocol.treasury_identity import (
            TreasuryManagedSetterObservation,
        )

        observed, keys, count = await self._treasury_activation_observation(
            policy, managed_hotkeys=managed_hotkeys
        )
        return observed, TreasuryManagedSetterObservation(
            block_hash=observed.finalized_block_hash,
            hotkeys=keys,
            permitted_count=count,
        )

    async def _treasury_activation_observation(
        self,
        policy: TreasuryEmissionPolicy,
        *,
        managed_hotkeys: tuple[str, ...] | None = None,
    ):
        """One request-local connection and exact hash; two unchanged read windows."""
        from ditto_screening_protocol.treasury_identity import (
            read_finalized_managed_weight_setters,
            read_finalized_weight_setters,
            read_treasury_dispatch_observation,
        )

        trace = TreasuryReadTrace()
        stage: Literal["identity", "setter_roster"] = "identity"
        try:
            async with (
                asyncio.timeout(8) as deadline,
                self._new_treasury_substrate(archive=True) as substrate,
            ):
                trace.client = substrate
                observed = await read_treasury_dispatch_observation(trace, policy)
                # Validate the same policy binding before any authorization read.
                TreasuryLedgerPin(
                    policy=policy,
                    policy_digest=policy.digest,
                    identity=observed.identity,
                )
                now = asyncio.get_running_loop().time()
                expires = deadline.when()
                # A synchronous decode may have crossed the first deadline
                # before its cancellation callback could run. Never renew an
                # already elapsed identity window into authorization reads.
                if expires is not None and now >= expires:
                    raise TimeoutError()
                stage = "setter_roster"
                trace.setters = True
                # The old path opened a second SDK connection with its own
                # eight-second deadline. Keep that window, but reuse only this
                # request's exact-hash metadata/transport, never permissions.
                deadline.reschedule(now + 8)
                if managed_hotkeys is None:
                    keys = await read_finalized_weight_setters(
                        trace, policy, block_hash=observed.finalized_block_hash
                    )
                    count = len(keys)
                else:
                    proof = await read_finalized_managed_weight_setters(
                        trace,
                        policy,
                        block_hash=observed.finalized_block_hash,
                        managed_hotkeys=managed_hotkeys,
                    )
                    keys, count = proof.hotkeys, proof.permitted_count
                trace.step = "connection_close"
                return observed, keys, count
        except TimeoutError as error:
            raise ChainTreasuryActivationReadError(
                stage, ChainTreasuryReadTimeoutError(trace.step)
            ) from error
        except Exception as error:
            raise ChainTreasuryActivationReadError(stage, error) from error

    async def get_treasury_receipt_proof(
        self,
        selector: TreasuryReceiptSelector | TreasuryMovementSelector,
        policy: TreasuryEmissionPolicy,
        *,
        sender: str,
        recipient: str,
        asset: str,
        recipient_hotkey: str | None,
        pinned_block: int,
        pinned_block_hash: str,
        pinned_uid: int,
    ) -> TreasuryChainProof:
        """Canonical finalized receipt, with existing archive fallback and no signer."""
        from async_substrate_interface import AsyncSubstrateInterface

        from ditto.chain.errors import (
            ChainTreasuryReceiptUnavailable,
            TreasuryReceiptReadProgress,
        )
        from ditto.chain.treasury_receipts import read_treasury_chain_proof

        attempts = 0
        progress = TreasuryReceiptReadProgress()
        timed_out = False
        for url in self._historical_substrate_urls():
            attempts += 1
            progress = TreasuryReceiptReadProgress()
            try:
                async with (
                    asyncio.timeout(self._config.archive_rpc_timeout_seconds),
                    AsyncSubstrateInterface(url=url) as substrate,
                ):
                    proof = await read_treasury_chain_proof(
                        substrate,
                        selector,
                        policy,
                        sender=sender,
                        recipient=recipient,
                        asset=asset,
                        recipient_hotkey=recipient_hotkey,
                        pinned_block=pinned_block,
                        pinned_block_hash=pinned_block_hash,
                        pinned_uid=pinned_uid,
                        progress=progress,
                    )
                    progress.phase = "connection_close"
                return proof
            except ValueError:
                # Complete data contradicting the claim is not provider failure.
                raise
            except Exception as error:
                timed_out = timed_out or isinstance(error, TimeoutError)
                # Provider addresses/credentials and raw exceptions stay private.
                continue
        raise ChainTreasuryReceiptUnavailable(
            progress.phase, attempts, timed_out=timed_out
        )

    async def get_runtime_interface_report(
        self, block: int | None = None
    ) -> RuntimeInterfaceReport:
        """Compare one runtime's consumed interfaces with audits; reads only."""
        from async_substrate_interface import AsyncSubstrateInterface

        from ditto.chain.runtime_interface_report import (
            read_runtime_interface_report,
        )

        failures: list[str] = []
        for url in self._historical_substrate_urls():
            try:
                async with (
                    asyncio.timeout(self._config.archive_rpc_timeout_seconds),
                    AsyncSubstrateInterface(url=url) as substrate,
                ):
                    return await read_runtime_interface_report(substrate, block=block)
            except ValueError:
                raise
            except Exception as error:
                failures.append(self._safe_rpc_error(error)[:200])
        raise ChainConnectionError(
            "runtime interface report unavailable: " + "; ".join(failures)
        )

    async def get_finalized_block(self) -> BlockInfo:
        """Return the current finalized chain block from Substrate."""

        urls = self._live_substrate_urls()
        for index, url in enumerate(urls):
            try:
                async with header_substrate(url) as substrate:
                    block_hash = await substrate.get_chain_finalised_head()
                    block_number = await substrate.get_block_number(block_hash)
                break
            except TimeoutError as e:
                if index + 1 < len(urls):
                    continue
                raise ChainTimeoutError("get_finalized_block() timed out") from e
            except Exception as e:
                if index + 1 < len(urls):
                    continue
                raise ChainConnectionError(
                    f"get_finalized_block() failed: {self._safe_rpc_error(e)}"
                ) from e
        if not block_hash or block_number is None:
            raise ExtrinsicNotFoundError("finalized chain head is unavailable")
        return BlockInfo(number=int(block_number), hash=str(block_hash).lower())

    async def get_finalized_block_hash(self, block_number: int) -> str:
        """Resolve one block hash only when that height is finalized."""

        if block_number < 0:
            raise ExtrinsicNotFoundError(
                f"finalized block number {block_number} is invalid"
            )
        urls = self._live_substrate_urls()
        not_finalized: ExtrinsicNotFoundError | None = None
        for index, url in enumerate(urls):
            try:
                async with header_substrate(url) as substrate:
                    finalized_hash = await substrate.get_chain_finalised_head()
                    finalized_number = await substrate.get_block_number(finalized_hash)
                    if finalized_number is None or block_number > int(finalized_number):
                        raise ExtrinsicNotFoundError(
                            f"block {block_number} is not finalized"
                        )
                    block_hash = await substrate.get_block_hash(block_number)
                break
            except ExtrinsicNotFoundError as e:
                # A lagging provider may not have finalized this height yet.
                not_finalized = e
                if index + 1 < len(urls):
                    continue
                raise
            except (ChainTimeoutError, ChainConnectionError):
                raise
            except TimeoutError as e:
                if index + 1 < len(urls):
                    continue
                if not_finalized is not None:
                    raise not_finalized from e
                raise ChainTimeoutError(
                    f"get_finalized_block_hash({block_number}) timed out"
                ) from e
            except Exception as e:
                if index + 1 < len(urls):
                    continue
                if not_finalized is not None:
                    raise not_finalized from e
                raise ChainConnectionError(
                    "get_finalized_block_hash"
                    f"({block_number}) failed: {self._safe_rpc_error(e)}"
                ) from e
        if not block_hash:
            raise ExtrinsicNotFoundError(
                f"no finalized block hash found for block number {block_number}"
            )
        return str(block_hash).lower()

    # --- Weight setting ---

    async def put_weights(self, weights: dict[str, float]) -> None:
        """Submit a weight vector via Pylon ``identity.put_weights``.

        Pylon handles the underlying retries (~200x across the epoch) and
        commit-reveal vs direct emission detection from subnet hyperparams.

        Args:
            weights: Mapping from hotkey SS58 to weight in [0, 1]. Sum need
                not equal 1; Pylon normalises. Hotkey and Weight are
                ``NewType`` aliases over ``str`` and ``float`` in Pylon, so
                plain values are accepted at runtime.

        Raises:
            ChainAuthError: When the client was opened without an identity or
                when the configured identity lacks the validator permit / stake
                Pylon requires to accept a weight submission.
            ChainConnectionError: When Pylon is unreachable or returns an
                unexpected non-auth error.
            ChainTimeoutError: When the request exceeds the configured timeout.
        """
        pylon = self._ensure_pylon()
        try:
            await pylon.v1.identity.put_weights(weights)
        except Exception as e:
            raise _translate_pylon_error(e, "put_weights") from e
        logger.info(
            f"put_weights submitted for netuid={self._config.netuid} "
            f"with {len(weights)} entries"
        )

    async def get_weights(self, netuid: int) -> ChainWeightsSnapshot:
        """Read the latest publicly revealed validator weight matrix natively.

        ``SubtensorModule.Weights`` is the chain's public, last-revealed matrix.
        Under commit-reveal it intentionally lags encrypted active commitments;
        callers must present it as observed chain state, not as a pending vector
        or a direct miner-emission calculation.

        The snapshot also carries the subnet's tempo position (:class:`ChainEpoch`)
        and the block's own timestamp, read at the same block hash, so a reader
        can say when the matrix is next folded into emissions without opening a
        second substrate connection. Both are optional decoration: a failed
        hyperparameter read yields ``epoch=None`` and leaves the matrix intact.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        urls = self._live_substrate_urls()
        for index, url in enumerate(urls):
            try:
                async with AsyncSubstrateInterface(url=url) as substrate:
                    block_hash = await substrate.get_chain_head()
                    header = await substrate.get_block_header(block_hash=block_hash)
                    block = _block_number_from_header(header)
                    weight_map = await substrate.query_map(
                        module=_SUBTENSOR_MODULE,
                        storage_function=_WEIGHTS_STORAGE,
                        params=[netuid],
                        block_hash=block_hash,
                        fully_exhaust=True,
                    )
                    key_map = await substrate.query_map(
                        module=_SUBTENSOR_MODULE,
                        storage_function=_KEYS_STORAGE,
                        params=[netuid],
                        block_hash=block_hash,
                        fully_exhaust=True,
                    )
                    owner_result = await substrate.query(
                        module=_SUBTENSOR_MODULE,
                        storage_function=_SUBNET_OWNER_HOTKEY_STORAGE,
                        params=[netuid],
                        block_hash=block_hash,
                    )
                    raw_weights = [
                        (int(uid), value or []) async for uid, value in weight_map
                    ]
                    hotkeys = {
                        int(uid): str(hotkey) async for uid, hotkey in key_map if hotkey
                    }
                    owner_hotkey_value = _unwrap_substrate_value(owner_result)
                    # Same connection, same block hash: the tempo position a reader
                    # sees therefore belongs to the very matrix beside it, and the
                    # extra reads cost one round trip each on a socket the matrix
                    # read already paid to open. Both are decoration on the matrix,
                    # so neither may fail the call -- see :meth:`_read_epoch`.
                    epoch = await self._read_epoch(substrate, netuid, block, block_hash)
                    block_timestamp = await self._read_block_timestamp(
                        substrate, block_hash
                    )
                break
            except TimeoutError as e:
                if index + 1 < len(urls):
                    continue
                raise ChainTimeoutError(
                    f"get_weights(netuid={netuid}) timed out"
                ) from e
            except Exception as e:
                if index + 1 < len(urls):
                    continue
                raise ChainConnectionError(
                    f"get_weights(netuid={netuid}) failed: {e}"
                ) from e

        vectors = []
        for validator_uid, raw_vector in raw_weights:
            validator_hotkey = hotkeys.get(validator_uid)
            if not validator_hotkey or not isinstance(raw_vector, (list, tuple)):
                continue
            weights = []
            for item in raw_vector:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    continue
                uid, value = int(item[0]), int(item[1])
                hotkey = hotkeys.get(uid)
                if hotkey and value > 0:
                    weights.append(ChainWeight(uid=uid, hotkey=hotkey, value=value))
            if weights:
                vectors.append(
                    ChainWeightVector(
                        validator_uid=validator_uid,
                        validator_hotkey=validator_hotkey,
                        weights=tuple(weights),
                    )
                )
        return ChainWeightsSnapshot(
            netuid=netuid,
            block=block,
            block_hash=str(block_hash),
            owner_hotkey=(str(owner_hotkey_value) if owner_hotkey_value else None),
            vectors=tuple(vectors),
            epoch=epoch,
            block_timestamp=block_timestamp,
            registered_hotkeys=frozenset(hotkeys.values()),
        )

    async def get_miner_emission_receipt(
        self,
        netuid: int,
        *,
        target_hotkeys: frozenset[str] | None = None,
        payout_block: int | None = None,
        allow_initialization_reveals: bool = False,
        substrate: Any | None = None,
    ) -> ChainMinerEmissionReceipt:
        """Read one finalized successful miner distribution, or fail closed.

        Positive weights are only inputs. The runtime's miner-incentive event
        proves server emission was calculated; successful mechanism completion
        proves distribution ran. Owner and associated hotkeys are excluded
        because that incentive is recycled/burned. Other miner incentive is
        credited to stake or collateral (including an auto-stake destination).

        The event is emitted during initialization. Read identities and weights
        at its parent block and reject matrix changes by default. The collector
        can opt into independently verified initialization reveals: the audited
        reader must prove every write precedes the payout and is attributable.
        Only those rows may differ, and their post-block vectors are consumed.
        Later or unexplained writes remain ambiguous and are never accepted.
        ``target_hotkeys`` bounds historical timestamp reads to validators whose
        vectors affect pending submissions; all vectors/update blocks remain.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        # Reuse the collector's archive provider for every read of this proof.
        # The caller owns an injected transport; do not close it here.
        context = (
            nullcontext(substrate)
            if substrate is not None
            else AsyncSubstrateInterface(url=self._live_substrate_urls()[0])
        )
        try:
            async with context as substrate:
                finalized_hash = await substrate.get_chain_finalised_head()
                finalized = _block_number_from_header(
                    await substrate.get_block_header(block_hash=finalized_hash)
                )

                async def read(name: str, at: str, params: list[Any]) -> Any:
                    return _unwrap_substrate_value(
                        await substrate.query(
                            module=_SUBTENSOR_MODULE,
                            storage_function=name,
                            params=params,
                            block_hash=at,
                        )
                    )

                block = (
                    _receipt_uint(payout_block)
                    if payout_block is not None
                    else _receipt_uint(
                        await read(_LAST_STEP_STORAGE, finalized_hash, [netuid])
                    )
                )
                if not 0 < block <= finalized:
                    raise ValueError("no finalized successful distribution")
                block_hash = await substrate.get_block_hash(block)
                parent_hash = await substrate.get_block_hash(block - 1)
                if not block_hash or not parent_hash:
                    raise ValueError("missing distribution block hashes")
                for at in (parent_hash, block_hash):
                    if (
                        _receipt_uint(await read("MechanismCountCurrent", at, [netuid]))
                        != 1
                    ):
                        raise ValueError("unsupported multi-mechanism emission")
                previous = _receipt_uint(
                    await read(_LAST_STEP_STORAGE, parent_hash, [netuid])
                )
                if (
                    previous >= block
                    or _receipt_uint(
                        await read(_LAST_STEP_STORAGE, block_hash, [netuid])
                    )
                    != block
                ):
                    raise ValueError("invalid successful distribution boundary")
                epoch_index = _receipt_uint(
                    await read(_SUBNET_EPOCH_INDEX_STORAGE, block_hash, [netuid])
                )
                owner = await read("SubnetOwner", parent_hash, [netuid])
                owner_hotkey = await read(
                    _SUBNET_OWNER_HOTKEY_STORAGE, parent_hash, [netuid]
                )
                owned = await read("OwnedHotkeys", parent_hash, [owner])
                if (
                    not isinstance(owner, str)
                    or not owner
                    or not isinstance(owner_hotkey, str)
                    or not owner_hotkey
                ):
                    raise ValueError("missing subnet ownership")
                if not isinstance(owned, list) or any(
                    not isinstance(h, str) for h in owned
                ):
                    raise ValueError("invalid owner-associated hotkeys")
                # Ownership can change in initialization before distribution,
                # while extrinsics can change it afterwards. Neither endpoint
                # alone identifies the burned recipients on a transition block.
                new_owner = await read("SubnetOwner", block_hash, [netuid])
                new_owner_hotkey = await read(
                    _SUBNET_OWNER_HOTKEY_STORAGE, block_hash, [netuid]
                )
                new_owned = await read("OwnedHotkeys", block_hash, [owner])
                if (
                    not isinstance(new_owner, str)
                    or not new_owner
                    or not isinstance(new_owner_hotkey, str)
                    or not new_owner_hotkey
                    or not isinstance(new_owned, list)
                    or any(not isinstance(h, str) for h in new_owned)
                ):
                    raise ValueError("missing post-distribution ownership")
                if (new_owner, new_owner_hotkey, new_owned) != (
                    owner,
                    owner_hotkey,
                    owned,
                ):
                    raise ChainEmissionReceiptUnavailable(
                        "subnet ownership changed during distribution block"
                    )
                excluded = {*owned, owner_hotkey}

                async def mapping(name: str, at: str) -> list[tuple[Any, Any]]:
                    result = await substrate.query_map(
                        module=_SUBTENSOR_MODULE,
                        storage_function=name,
                        params=[netuid],
                        block_hash=at,
                        fully_exhaust=True,
                    )
                    return [(k, v) async for k, v in result]

                key_rows = await mapping(_KEYS_STORAGE, parent_hash)
                hotkeys: dict[int, str] = {}
                for uid_raw, hotkey in key_rows:
                    uid = _receipt_uint(uid_raw)
                    if uid in hotkeys or not isinstance(hotkey, str) or not hotkey:
                        raise ValueError("invalid UID mapping")
                    hotkeys[uid] = hotkey
                if len(set(hotkeys.values())) != len(hotkeys):
                    raise ValueError("duplicate registered hotkey")
                reveal_uids: set[int] = set()
                if allow_initialization_reveals:
                    from ditto.chain.source_emission_verifier import (
                        read_source_emission_block,
                    )

                    source_block = await read_source_emission_block(
                        substrate, netuid=netuid, block=block
                    )
                    if (
                        source_block.block_hash != block_hash
                        or source_block.reset_reason
                        or not source_block.payout_initialization_reveals
                    ):
                        raise ChainEmissionReceiptUnavailable(
                            "initialization reveals are not proven before payout"
                        )
                    revealed_hotkeys = {
                        item.validator_hotkey for item in source_block.updates
                    }
                    reveal_uids = {
                        uid
                        for uid, hotkey in hotkeys.items()
                        if hotkey in revealed_hotkeys
                    }
                    if len(reveal_uids) != len(source_block.updates):
                        raise ValueError("incomplete revealed validator mapping")

                raw_weights = await mapping(_WEIGHTS_STORAGE, parent_hash)
                new_weights = await mapping(_WEIGHTS_STORAGE, block_hash)
                if raw_weights != new_weights:
                    # A malformed/empty archive response is not evidence of an
                    # immutable transition: retain the block for another provider.
                    for rows in (raw_weights, new_weights):
                        if not rows or len({uid for uid, _ in rows}) != len(rows):
                            raise ValueError("incomplete distribution weight matrix")
                        for uid, vector in rows:
                            if _receipt_uint(uid) not in hotkeys or not isinstance(
                                vector, list
                            ):
                                raise ValueError("invalid distribution weight matrix")
                            for pair in vector:
                                if (
                                    not isinstance(pair, (list, tuple))
                                    or len(pair) != 2
                                ):
                                    raise ValueError("invalid distribution weight pair")
                                if (
                                    _receipt_uint(pair[0]) not in hotkeys
                                    or _receipt_uint(pair[1]) > 65535
                                ):
                                    raise ValueError(
                                        "invalid distribution weight value"
                                    )
                    old_rows, new_rows = dict(raw_weights), dict(new_weights)
                    if any(
                        old_rows.get(uid) != new_rows.get(uid)
                        and uid not in reveal_uids
                        for uid in old_rows.keys() | new_rows.keys()
                    ):
                        raise ChainEmissionReceiptUnavailable(
                            "weights changed during distribution block"
                        )
                if reveal_uids:
                    raw_weights = new_weights
                updates = await read("LastUpdate", parent_hash, [netuid])
                new_updates = await read("LastUpdate", block_hash, [netuid])
                if any(
                    not isinstance(values, list)
                    or len(values) != len(hotkeys)
                    or any(
                        isinstance(v, bool) or not isinstance(v, int) or v < 0
                        for v in values
                    )
                    for values in (updates, new_updates)
                ):
                    raise ValueError("invalid validator update arrays")
                if any(
                    old != new and uid not in reveal_uids
                    for uid, (old, new) in enumerate(
                        zip(updates, new_updates, strict=True)
                    )
                ):
                    raise ChainEmissionReceiptUnavailable(
                        "weight updates changed during distribution block"
                    )
                if reveal_uids:
                    updates = new_updates
                events = _unwrap_substrate_value(
                    await substrate.query(
                        module=_SYSTEM_MODULE,
                        storage_function="Events",
                        block_hash=block_hash,
                    )
                )
                if not isinstance(events, list) or any(
                    not isinstance(e, dict) for e in events
                ):
                    raise ValueError("invalid emission events")
                amounts = None
                for event in events:
                    if (
                        event.get("module_id") != _SUBTENSOR_MODULE
                        or event.get("event_id") != "IncentiveAlphaEmittedToMiners"
                    ):
                        continue
                    payload = event.get("event")
                    attrs = (
                        payload.get("attributes") if isinstance(payload, dict) else None
                    )
                    if not isinstance(attrs, dict) or set(attrs) != {
                        "netuid",
                        "emissions",
                    }:
                        raise ValueError("unsupported miner emission event schema")
                    if _receipt_uint(attrs["netuid"]) != netuid:
                        continue
                    if amounts is not None or event.get("phase") != "Initialization":
                        raise ValueError("ambiguous miner emission event")
                    amounts = attrs["emissions"]
                if not isinstance(amounts, list) or set(hotkeys) != set(
                    range(len(amounts))
                ):
                    raise ValueError("missing emission event or incomplete UID mapping")
                earnings = tuple(
                    ChainMinerEarning(uid, hotkeys[uid], _receipt_uint(amount))
                    for uid, amount in enumerate(amounts)
                    if _receipt_uint(amount) > 0 and hotkeys[uid] not in excluded
                )
                vectors: list[ChainWeightVector] = []
                last_updates: list[tuple[int, int]] = []
                timestamps: list[tuple[int, int]] = []
                timestamp_cache: dict[int, int] = {}
                seen: set[int] = set()
                for uid_raw, raw_vector in raw_weights:
                    uid = _receipt_uint(uid_raw)
                    if (
                        uid in seen
                        or uid not in hotkeys
                        or not isinstance(raw_vector, list)
                    ):
                        raise ValueError("invalid validator matrix")
                    seen.add(uid)
                    weights: list[ChainWeight] = []
                    destinations: set[int] = set()
                    for item in raw_vector:
                        if not isinstance(item, (list, tuple)) or len(item) != 2:
                            raise ValueError("invalid validator weight")
                        target, value = (_receipt_uint(v) for v in item)
                        if (
                            target not in hotkeys
                            or target in destinations
                            or value > 65535
                        ):
                            raise ValueError("invalid validator weight destination")
                        destinations.add(target)
                        if value:
                            weights.append(ChainWeight(target, hotkeys[target], value))
                    if not weights:
                        continue
                    update = _receipt_uint(updates[uid])
                    if not (
                        0 < update < block or update == block and uid in reveal_uids
                    ):
                        raise ValueError("invalid validator update block")
                    vectors.append(ChainWeightVector(uid, hotkeys[uid], tuple(weights)))
                    last_updates.append((uid, update))
                    if target_hotkeys is not None and not any(
                        weight.hotkey in target_hotkeys for weight in weights
                    ):
                        continue
                    if update not in timestamp_cache:
                        update_hash = await substrate.get_block_hash(update)
                        timestamp = await self._read_block_timestamp(
                            substrate, update_hash
                        )
                        if timestamp is None and update_hash:
                            # Old, still-revealed vectors can outlive live-node
                            # state retention. The existing provider fallback
                            # bounds each archive request and keeps secrets safe.
                            timestamp = await self.get_block_timestamp(update_hash)
                        if timestamp is None or timestamp <= 0:
                            raise ValueError("missing validator update timestamp")
                        timestamp_cache[update] = timestamp
                    timestamps.append((uid, timestamp_cache[update]))
                timestamp = await self._read_block_timestamp(substrate, block_hash)
                if (
                    timestamp is None
                    or timestamp <= 0
                    or any(t > timestamp for _, t in timestamps)
                ):
                    raise ValueError("invalid distribution timestamp")
                return ChainMinerEmissionReceipt(
                    netuid,
                    block,
                    str(block_hash),
                    timestamp,
                    epoch_index,
                    previous,
                    owner_hotkey,
                    earnings,
                    tuple(vectors),
                    tuple(last_updates),
                    tuple(timestamps),
                    registered_hotkeys=tuple(sorted(hotkeys.values())),
                )
        except ChainEmissionReceiptUnavailable:
            raise
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_miner_emission_receipt({netuid}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_miner_emission_receipt({netuid}) failed: "
                f"{self._safe_rpc_error(e)}"
            ) from e

    async def read_epoch_schedule(self, netuid: int) -> EpochSchedule:
        """Read the subnet's stateful epoch position at one finalized head.

        Five storage reads at one block hash -- ``LastEpochBlock``,
        ``PendingEpochAt``, ``SubnetEpochIndex``, ``Tempo`` and
        ``BlocksSinceLastStep`` -- plus the block's own timestamp. This is the
        identity the epoch-pinned ledger keys on. SDK startup metadata and all
        six storage queries share one request-local finalized hash; another
        invocation obtains a new finalized head. Unlike :meth:`_read_epoch`
        it fails loud: a pin taken against a half-read schedule would be worse
        than no pin. It deliberately does not read the timelocked commit map
        (``read_weight_diagnostics`` does; that is a diagnostic, not a clock).

        Every ledger response is gated on this read, so it tries the archive
        providers before the public live entrypoint, which refuses websocket
        handshakes with HTTP 429 under load. Each provider reads its own
        finalized head; nothing is mixed across providers.
        """
        failures: list[tuple[str, Exception]] = []
        urls = tuple(
            dict.fromkeys((*self._historical_substrate_urls(), self._substrate_url()))
        )
        for url in urls:
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with asyncio.timeout(self._config.archive_rpc_timeout_seconds):
                    return await self._read_epoch_schedule_from(url, netuid)
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "epoch schedule read failed provider=%s error=%s",
                    provider,
                    self._safe_rpc_error(error),
                )
        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if all(
            isinstance(error, (TimeoutError, ChainTimeoutError))
            for _, error in failures
        ):
            raise ChainTimeoutError(
                f"read_epoch_schedule({netuid}) timed out: {summary}"
            )
        # One provider's typed refusal (a rejected archive key) still fails over;
        # only a type every provider agreed on reaches the caller unchanged. Each
        # provider's failure is already logged above.
        last = failures[-1][1]
        if isinstance(last, ChainError) and all(
            type(error) is type(last) for _, error in failures
        ):
            raise last
        raise ChainConnectionError(f"read_epoch_schedule({netuid}) failed: {summary}")

    async def _read_epoch_schedule_from(self, url: str, netuid: int) -> EpochSchedule:
        """Read one provider's epoch schedule at its own finalized head."""
        from ditto.chain.weight_diagnostics import predict_next_epoch_block

        async with self._new_treasury_substrate(url=url) as substrate:
            block_hash = await substrate.get_chain_finalised_head()
            header = await substrate.get_block_header(block_hash=block_hash)
            block = _block_number_from_header(header)

            async def read(name: str) -> int | None:
                return _as_int(
                    await substrate.query(
                        module=_SUBTENSOR_MODULE,
                        storage_function=name,
                        params=[netuid],
                        block_hash=block_hash,
                    )
                )

            last_epoch, pending_at, index, tempo, since = await asyncio.gather(
                read(_LAST_EPOCH_BLOCK_STORAGE),
                read(_PENDING_EPOCH_AT_STORAGE),
                read(_SUBNET_EPOCH_INDEX_STORAGE),
                read(_TEMPO_STORAGE),
                read(_BLOCKS_SINCE_STEP_STORAGE),
            )
            block_timestamp = await self._read_block_timestamp(substrate, block_hash)
        if (
            last_epoch is None
            or pending_at is None
            or index is None
            or tempo is None
            or since is None
            or not tempo
            or last_epoch > block
        ):
            raise ChainConnectionError(
                f"epoch schedule for netuid={netuid} is unusable "
                f"(last_epoch={last_epoch} pending={pending_at} index={index} "
                f"tempo={tempo} since={since} block={block})"
            )
        return EpochSchedule(
            netuid=netuid,
            subnet_epoch_index=index,
            last_epoch_block=last_epoch,
            pending_epoch_at=pending_at,
            tempo=tempo,
            blocks_since_last_step=since,
            block=block,
            block_hash=str(block_hash),
            block_timestamp=block_timestamp,
            next_epoch_block=predict_next_epoch_block(
                last_epoch_block=last_epoch,
                pending_epoch_at=pending_at,
                tempo=tempo,
                blocks_since_last_step=since,
                current_block=block,
            ),
        )

    async def _read_epoch(
        self, substrate: Any, netuid: int, block: int, block_hash: str
    ) -> ChainEpoch | None:
        """Read the subnet's tempo position at the caller's block, fail-soft.

        ``tempo`` and ``LastMechansimStepBlock`` between them pin both the
        length and the phase of the epoch cycle, so the next tick is simply
        ``last_step + tempo``. Deriving the phase from chain state rather than
        recomputing Subtensor's epoch predicate matters: the predicate has
        changed shape across runtimes (SN118's observed cycle is ``tempo``
        blocks, not the ``tempo + 1`` the older published formula implies), and
        a stale reimplementation would put out a confidently wrong countdown
        instead of no countdown.

        Returns ``None`` -- never raises -- when any required read fails or
        comes back empty. The caller's contract is the weight matrix; a missing
        countdown is a degraded panel, a failed matrix read is a dead one.
        """
        try:
            tempo = _as_int(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_TEMPO_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
            last_step = _as_int(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_LAST_STEP_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
            blocks_since = _as_int(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_BLOCKS_SINCE_STEP_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
            commit_reveal = _unwrap_substrate_value(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_COMMIT_REVEAL_ENABLED_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
            reveal_period = _as_int(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_REVEAL_PERIOD_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
            rate_limit = _as_int(
                await substrate.query(
                    module=_SUBTENSOR_MODULE,
                    storage_function=_WEIGHTS_RATE_LIMIT_STORAGE,
                    params=[netuid],
                    block_hash=block_hash,
                )
            )
        except Exception as e:  # noqa: BLE001 - decoration must not fail the matrix
            logger.warning("epoch read for netuid=%s failed: %s", netuid, e)
            return None

        # A zero (or absent) tempo is Subtensor's "this subnet never steps"
        # encoding, and a last step ahead of the read block is nonsense; either
        # way there is no honest countdown to publish.
        if not tempo or last_step is None or last_step > block:
            logger.warning(
                "epoch read for netuid=%s unusable (tempo=%s last_step=%s block=%s)",
                netuid,
                tempo,
                last_step,
                block,
            )
            return None

        elapsed = block - last_step
        # ``BlocksSinceLastStep`` is the chain's own counter for the same
        # quantity and agrees with the subtraction today. It is read purely as a
        # tripwire: a divergence means the runtime changed what one of these two
        # storage items means, which is the failure that would let this publish
        # a confidently wrong countdown. Log it rather than pick a winner.
        if blocks_since is not None and blocks_since != elapsed:
            logger.warning(
                "epoch counters disagree for netuid=%s: block-last_step=%d but "
                "BlocksSinceLastStep=%d; the countdown may be off by the gap",
                netuid,
                elapsed,
                blocks_since,
            )
        next_block = last_step + tempo
        return ChainEpoch(
            tempo=tempo,
            last_step_block=last_step,
            blocks_since_last_step=elapsed,
            next_epoch_block=next_block,
            blocks_until_next_epoch=max(0, next_block - block),
            commit_reveal_enabled=(
                None if commit_reveal is None else bool(commit_reveal)
            ),
            reveal_period_epochs=reveal_period,
            weights_rate_limit=rate_limit,
        )

    async def _read_block_timestamp(
        self, substrate: Any, block_hash: str
    ) -> int | None:
        """Unix seconds of ``block_hash`` from ``Timestamp.Now``, fail-soft.

        The countdown anchors on the block's own clock rather than on the API
        server's, so a server whose clock has drifted cannot shift the target
        every reader sees. Fail-soft for the same reason as :meth:`_read_epoch`:
        consumers fall back to the response's ``generated_at``.
        """
        try:
            raw = _unwrap_substrate_value(
                await substrate.query(
                    module=_TIMESTAMP_MODULE,
                    storage_function=_TIMESTAMP_NOW_STORAGE,
                    block_hash=block_hash,
                )
            )
        except Exception as e:  # noqa: BLE001 - decoration must not fail the matrix
            logger.warning("block timestamp read failed: %s", e)
            return None
        return None if raw is None else int(raw) // 1000

    # --- Success status (Pylon gap) ---

    async def get_extrinsic_events(
        self, block_hash: str, extrinsic_index: int
    ) -> list[dict[str, Any]]:
        """Read finalized ``System.Events`` records for one extrinsic index.

        Pylon does not surface extrinsic events; this fills that gap via
        ``async-substrate-interface`` against the configured archive failover
        list. Fails closed with :class:`ExtrinsicNotFoundError` unless a
        ``System.ExtrinsicSuccess`` or ``System.ExtrinsicFailed`` event is
        present for ``extrinsic_index`` at ``block_hash``.

        Args:
            block_hash: Canonical block hash containing the extrinsic.
            extrinsic_index: Zero-based index of the extrinsic within the block.

        Returns:
            All event records emitted during ``ApplyExtrinsic(extrinsic_index)``
            in emission order.

        Raises:
            ExtrinsicNotFoundError: When neither ``ExtrinsicSuccess`` nor
                ``ExtrinsicFailed`` is found for ``extrinsic_index``.
            ChainConnectionError: When no archive node can serve the block.
            ChainTimeoutError: When every archive query times out.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        try:
            events = await self._query_historical_storage(
                AsyncSubstrateInterface,
                module=_SYSTEM_MODULE,
                storage_function="Events",
                block_hash=block_hash,
            )
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_extrinsic_events({block_hash}, {extrinsic_index}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_extrinsic_events({block_hash}, {extrinsic_index}) failed: "
                f"{self._safe_rpc_error(e)}"
            ) from e

        matched: list[dict[str, Any]] = []
        has_terminal_event = False
        for record in _iter_event_records(events):
            # async-substrate-interface returns flat dicts with ``phase`` (str)
            # and ``extrinsic_idx`` (int | None); also accept dict phases
            # ``{"ApplyExtrinsic": idx}``.
            phase = record.get("phase")
            if isinstance(phase, dict):
                idx = phase.get(_APPLY_EXTRINSIC_PHASE)
            elif phase == _APPLY_EXTRINSIC_PHASE:
                idx = record.get("extrinsic_idx")
            else:
                continue
            if type(idx) is not int or idx != extrinsic_index:
                continue
            matched.append(record)
            module_id, event_id = _event_identity(record)
            if module_id == _SYSTEM_MODULE and event_id in (
                _EXTRINSIC_SUCCESS_EVENT,
                _EXTRINSIC_FAILED_EVENT,
            ):
                has_terminal_event = True

        if not has_terminal_event:
            raise ExtrinsicNotFoundError(
                f"no ExtrinsicSuccess/Failed event for index {extrinsic_index} "
                f"at block {block_hash}"
            )
        return matched

    async def check_extrinsic_success(
        self, block_hash: str, extrinsic_index: int
    ) -> bool:
        """Read ``system.Events`` at ``block_hash`` to resolve extrinsic success.

        Pylon does NOT surface ``system.ExtrinsicSuccess`` / ``ExtrinsicFailed``
        events; this method fills that gap via :meth:`get_extrinsic_events`.
        The main caller is ``ditto.api.payment_verifier``, which uses this to
        confirm a miner's upload-payment extrinsic actually executed
        successfully on chain after Pylon has confirmed its call args.

        Args:
            block_hash: Block hash containing the extrinsic. Typically
                obtained from extrinsic finalisation on the submitter side.
            extrinsic_index: Zero-based index of the extrinsic within the block.

        Returns:
            ``True`` on ``ExtrinsicSuccess`` at the matching index,
            ``False`` on ``ExtrinsicFailed``.

        Raises:
            ExtrinsicNotFoundError: When neither success nor failure event is
                found for ``extrinsic_index`` at the block.
            ChainConnectionError: When the substrate node is unreachable.
            ChainTimeoutError: When the events query exceeds its timeout.
        """
        records = await self.get_extrinsic_events(block_hash, extrinsic_index)
        saw_success = False
        for record in records:
            module_id, event_id = _event_identity(record)
            if module_id != _SYSTEM_MODULE:
                continue
            if event_id == _EXTRINSIC_FAILED_EVENT:
                return False
            if event_id == _EXTRINSIC_SUCCESS_EVENT:
                saw_success = True
        if saw_success:
            return True
        raise ExtrinsicNotFoundError(
            f"no ExtrinsicSuccess/Failed event for index {extrinsic_index} "
            f"at block {block_hash}"
        )

    async def get_coldkey_for_hotkey(self, hotkey: str, block_hash: str) -> str:
        """Read ``SubtensorModule.Owner(hotkey)`` at ``block_hash``.

        Used by :mod:`ditto.api_server.payment_verifier` to confirm the
        payment extrinsic was signed by the same coldkey that owns the
        claimed hotkey at payment time. Pylon does not expose historical
        coldkey ownership keyed by ``block_hash``, so this method fills
        the gap via ``async-substrate-interface`` in the same shape as
        :meth:`check_extrinsic_success`.

        Args:
            hotkey: SS58-encoded hotkey to look up the owner for.
            block_hash: Block hash at which to read the storage entry.

        Returns:
            SS58-encoded coldkey that owns ``hotkey`` at ``block_hash``.

        Raises:
            ExtrinsicNotFoundError: When the storage entry is empty
                (hotkey was not registered at that block).
            ChainConnectionError: When the substrate node is unreachable.
            ChainTimeoutError: When the query exceeds its timeout.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        try:
            result = await self._query_historical_storage(
                AsyncSubstrateInterface,
                module=_SUBTENSOR_MODULE,
                storage_function=_OWNER_STORAGE,
                params=[hotkey],
                block_hash=block_hash,
            )
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_coldkey_for_hotkey({hotkey}, {block_hash}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_coldkey_for_hotkey({hotkey}, {block_hash}) failed: "
                f"{self._safe_rpc_error(e)}"
            ) from e

        coldkey = _unwrap_substrate_value(result)
        if not coldkey:
            raise ExtrinsicNotFoundError(
                f"no Owner entry for hotkey {hotkey} at block {block_hash}"
            )
        return str(coldkey)

    async def get_subnet_owner_coldkey(self, netuid: int, block_hash: str) -> str:
        """Read ``SubtensorModule.SubnetOwner(netuid)`` at ``block_hash``.

        Raises:
            ChainConnectionError: When the node is unreachable or has no owner
                for the subnet, which is never a valid answer for a live one.
            ChainTimeoutError: When the query exceeds its timeout.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        try:
            result = await self._query_historical_storage(
                AsyncSubstrateInterface,
                module=_SUBTENSOR_MODULE,
                storage_function="SubnetOwner",
                params=[netuid],
                block_hash=block_hash,
            )
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_subnet_owner_coldkey({netuid}, {block_hash}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_subnet_owner_coldkey({netuid}, {block_hash}) failed: "
                f"{self._safe_rpc_error(e)}"
            ) from e
        coldkey = _unwrap_substrate_value(result)
        if not coldkey:
            raise ChainConnectionError(f"subnet {netuid} has no owner on chain")
        return str(coldkey)

    async def get_hotkey_commitment(
        self, hotkey: str, netuid: int
    ) -> HotkeyCommitment | None:
        """Read ``Commitments.CommitmentOf(netuid, hotkey)`` at the finalized head.

        The model_context competition reads a miner's ``dcpm1:`` commitment
        and its block (the submission's priority). ``None`` when the hotkey
        has no commitment on ``netuid``.

        Raises:
            ChainConnectionError: When no provider answers.
            ChainTimeoutError: When every provider times out.
        """
        from async_substrate_interface import AsyncSubstrateInterface

        head = await self.get_finalized_block()
        try:
            result = await self._query_historical_storage(
                AsyncSubstrateInterface,
                module=_COMMITMENTS_MODULE,
                storage_function=_COMMITMENT_OF_STORAGE,
                params=[netuid, hotkey],
                block_hash=head.hash,
            )
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_hotkey_commitment({hotkey}, {netuid}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_hotkey_commitment({hotkey}, {netuid}) failed: "
                f"{self._safe_rpc_error(e)}"
            ) from e
        decoded = decode_commitment_registration(_unwrap_substrate_value(result))
        if decoded is None:
            return None
        block, data = decoded
        return HotkeyCommitment(
            hotkey=hotkey,
            netuid=netuid,
            block=block,
            data=data,
            read_at_block=head.number,
        )

    async def get_block_timestamp(self, block_hash: str) -> int:
        """Read ``Timestamp.Now`` at ``block_hash`` and return seconds.

        Substrate's ``pallet_timestamp`` stores the block time as a u64
        millisecond unix timestamp. The payment verifier needs seconds
        to populate the ``evaluation_payments.timestamp`` column (which
        is a tz-aware ``datetime`` built from this value). Conversion
        happens here so callers never see the ms representation.

        Args:
            block_hash: Block hash at which to read the storage entry.

        Returns:
            Block timestamp as unix seconds (integer).

        Raises:
            ExtrinsicNotFoundError: When the storage entry is empty
                (the block does not exist in the archive).
            ChainConnectionError: When the substrate node is unreachable.
            ChainTimeoutError: When the query exceeds its timeout.
        """
        return (await self.get_block_timestamp_ms(block_hash)) // 1000

    async def get_block_timestamp_ms(self, block_hash: str) -> int:
        """Keep native precision for comparing custody intent and execution."""
        from async_substrate_interface import AsyncSubstrateInterface

        try:
            result = await self._query_historical_storage(
                AsyncSubstrateInterface,
                module=_TIMESTAMP_MODULE,
                storage_function=_TIMESTAMP_NOW_STORAGE,
                block_hash=block_hash,
            )
        except TimeoutError as e:
            raise ChainTimeoutError(
                f"get_block_timestamp({block_hash}) timed out"
            ) from e
        except Exception as e:
            raise ChainConnectionError(
                f"get_block_timestamp({block_hash}) failed: {self._safe_rpc_error(e)}"
            ) from e

        raw = _unwrap_substrate_value(result)
        if raw is None:
            raise ExtrinsicNotFoundError(
                f"no Timestamp.Now entry at block {block_hash}"
            )
        return int(raw)

    def _substrate_url(self) -> str:
        """Resolve substrate WebSocket URL for the configured network identifier."""
        network = self._config.subtensor_network
        if network == "finney":
            return _FINNEY_WS_URL
        if network == "test":
            return _TEST_WS_URL
        if network == "local":
            return _LOCAL_WS_URL
        return network

    def _live_substrate_urls(self) -> tuple[str, ...]:
        """Return the paid provider first, then the network's live entrypoint.

        The public Finney entrypoint refuses websocket handshakes with HTTP 429
        under load, so every live read prefers the configured paid node and
        keeps the entrypoint only as a fallback. ``subtensor_network`` stays
        the network identity; this chooses transport only.
        """
        urls: list[str] = []
        configured_url = self._configured_archive_url()
        if configured_url:
            urls.append(configured_url)
        urls.append(self._substrate_url())
        return tuple(dict.fromkeys(urls))

    def _configured_archive_url(self) -> str | None:
        """Return the configured provider URL with its credential attached."""
        url = self._config.archive_rpc_url
        if not url:
            return None
        api_key = self._config.archive_rpc_api_key
        auth_mode = self._config.archive_rpc_auth_mode
        if not api_key or auth_mode == "none":
            return url
        if auth_mode == "path":
            return f"{url.rstrip('/')}/{quote(api_key, safe='')}"
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}authorization={quote(api_key, safe='')}"

    def _historical_substrate_urls(self) -> tuple[str, ...]:
        """Return configured archive first, then credential-free fallbacks.

        A configured URL without a key is still usable when the provider offers
        a free tier. A missing, rejected, or exhausted paid credential never
        removes the built-in public archives from the try list.
        """
        urls: list[str] = []
        configured_url = self._configured_archive_url()
        if configured_url:
            urls.append(configured_url)
        urls.extend(self._config.public_archive_rpc_urls)
        if not urls:
            urls.append(self._substrate_url())
        # Preserve order while preventing duplicate calls when an operator
        # configures one of the built-in public endpoints explicitly.
        return tuple(dict.fromkeys(urls))

    async def _query_historical_storage(
        self,
        substrate_factory: Any,
        *,
        module: str,
        storage_function: str,
        block_hash: str,
        params: list[Any] | None = None,
    ) -> Any:
        """Query archive providers in order and return the first successful read."""
        failures: list[tuple[str, Exception]] = []
        for url in self._historical_substrate_urls():
            provider = urlsplit(url).hostname or "configured archive"
            try:
                async with asyncio.timeout(self._config.archive_rpc_timeout_seconds):
                    async with substrate_factory(url=url) as substrate:
                        query_kwargs: dict[str, Any] = {
                            "module": module,
                            "storage_function": storage_function,
                            "block_hash": block_hash,
                        }
                        if params is not None:
                            query_kwargs["params"] = params
                        return await substrate.query(**query_kwargs)
            except Exception as error:
                failures.append((provider, error))
                logger.warning(
                    "historical archive read failed provider=%s error=%s",
                    provider,
                    self._safe_rpc_error(error),
                )

        summary = "; ".join(
            f"{provider}: {self._safe_rpc_error(error)}" for provider, error in failures
        )
        if failures and all(isinstance(error, TimeoutError) for _, error in failures):
            raise TimeoutError(summary)
        raise RuntimeError(summary or "no historical archive endpoint configured")

    def _safe_rpc_error(self, error: Exception) -> str:
        """Render an RPC exception with configured credentials redacted."""
        detail = str(error)
        api_key = self._config.archive_rpc_api_key
        if not api_key:
            return detail
        return detail.replace(api_key, "<redacted>").replace(
            quote(api_key, safe=""), "<redacted>"
        )


def _translate_pylon_error(exc: Exception, op: str) -> Exception:
    """Map a Pylon SDK exception to a :class:`ChainError` subclass.

    Imports Pylon's exception module lazily so unit tests that stub
    ``pylon_client`` via ``sys.modules`` do not need the real types.
    Falls back to :class:`ChainConnectionError` when the SDK is not
    importable or the exception is not a Pylon type.

    Mapping:

    - ``PylonNotFound`` -> :class:`ExtrinsicNotFoundError`
    - ``PylonTimeoutException`` or stdlib ``TimeoutError`` -> :class:`ChainTimeoutError`
    - ``PylonUnauthorized`` or ``PylonForbidden`` -> :class:`ChainAuthError`
    - ``PylonClosed`` or anything else -> :class:`ChainConnectionError`
    """
    try:
        from pylon_client.artanis import (
            PylonClosed,
            PylonForbidden,
            PylonNotFound,
            PylonTimeoutException,
            PylonUnauthorized,
        )
    except Exception:
        return ChainConnectionError(f"{op} failed: {exc}")

    if isinstance(exc, PylonNotFound):
        return ExtrinsicNotFoundError(f"{op} not found: {exc}")
    if isinstance(exc, PylonTimeoutException):
        return ChainTimeoutError(f"{op} timed out: {exc}")
    if isinstance(exc, (PylonUnauthorized, PylonForbidden)):
        return ChainAuthError(f"{op} rejected by Pylon auth: {exc}")
    if isinstance(exc, PylonClosed):
        return ChainConnectionError(f"{op} on closed client: {exc}")
    if isinstance(exc, TimeoutError):
        return ChainTimeoutError(f"{op} timed out: {exc}")
    return ChainConnectionError(f"{op} failed: {exc}")


def _extrinsic_info_from_substrate(
    raw: Any, block_number: int, extrinsic_index: int
) -> ExtrinsicInfo:
    """Build an :class:`ExtrinsicInfo` from an async-substrate block extrinsic.

    ``get_block`` yields scale-codec ``GenericExtrinsic`` objects whose
    ``value`` is ``{"extrinsic_hash", "address", "call": {"call_module",
    "call_function", "call_args": [{"name", "type", "value"}]}}`` -- the same
    call shape Pylon returns, so the verifier reads both identically.
    """
    value = getattr(raw, "value", raw)
    if not isinstance(value, dict):
        value = {}
    call = value.get("call")
    if not isinstance(call, dict):
        call = {}
    return ExtrinsicInfo(
        block_number=block_number,
        extrinsic_index=extrinsic_index,
        extrinsic_hash=str(value.get("extrinsic_hash") or ""),
        call_module=str(call.get("call_module") or ""),
        call_function=str(call.get("call_function") or ""),
        call_args=_call_args_to_dict(call.get("call_args")),
        signer_address=str(value.get("address") or ""),
    )


def _block_number_from_header(header: Any) -> int:
    """Extract the decoded block number from async-substrate header shapes."""
    if isinstance(header, dict):
        nested = header.get("header")
        source = nested if isinstance(nested, dict) else header
        value = source.get("number")
        if isinstance(value, str):
            return int(value, 0)
        if isinstance(value, int):
            return value
    raise ValueError("substrate block header omitted a valid number")


def _iter_event_records(events: Any) -> list[dict[str, Any]]:
    """Normalize a substrate query result into a list of event-record dicts.

    The exact shape returned by ``async-substrate-interface`` depends on the
    library version; accept a list, a ``.value``-wrapped object, or anything
    that looks like a sequence of dict-like records.
    """
    if events is None:
        return []
    value = getattr(events, "value", events)
    if isinstance(value, list):
        records: list[dict[str, Any]] = []
        for item in value:
            rec = getattr(item, "value", item)
            if isinstance(rec, dict):
                records.append(dict(rec))
        return records
    return []


def _event_identity(record: dict[str, Any]) -> tuple[str, str]:
    """Return ``(module_id, event_id)`` from a flat or nested event record."""
    nested = record.get("event")
    src = nested if isinstance(nested, dict) else {}
    module_id = str(record.get("module_id") or src.get("module_id") or "")
    event_id = str(record.get("event_id") or src.get("event_id") or "")
    return module_id, event_id


def _commitment_bytes(raw: Any) -> bytes | None:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, str):
        try:
            return bytes.fromhex(raw.removeprefix("0x"))
        except ValueError:
            return None
    if isinstance(raw, (list, tuple)) and all(
        type(b) is int and 0 <= b <= 255 for b in raw
    ):
        return bytes(raw)
    return None


def decode_commitment_registration(value: Any) -> tuple[int, bytes] | None:
    """``(block, first field bytes)`` from a decoded ``CommitmentOf`` value.

    The pallet stores ``Registration { deposit, block, info: CommitmentInfo
    { fields: [Data] } }``; ``async-substrate-interface`` decodes ``Data::RawN``
    as ``{"RawN": "0x..."}`` (as ``bittensor``'s ``decode_metadata`` reads
    it), sometimes with the field list wrapped once more. Any other shape, or
    a non-``Raw`` first field, reads as empty data at the stamped block.
    """
    if not isinstance(value, dict):
        return None
    block = value.get("block")
    if type(block) is not int or block < 0:
        return None
    info = value.get("info")
    fields = info.get("fields") if isinstance(info, dict) else None
    while (
        isinstance(fields, (list, tuple))
        and len(fields) == 1
        and isinstance(fields[0], (list, tuple))
    ):
        fields = fields[0]
    if not isinstance(fields, (list, tuple)) or not fields:
        return block, b""
    first = fields[0]
    if isinstance(first, dict) and len(first) == 1:
        key, raw = next(iter(first.items()))
        if str(key).startswith("Raw"):
            data = _commitment_bytes(raw)
            return block, data if data is not None else b""
    return block, b""


def _unwrap_substrate_value(result: Any) -> Any:
    """Return the inner ``value`` for a scalar substrate storage query.

    ``async-substrate-interface`` wraps scalar storage reads in an object
    exposing ``.value``; some versions return the value directly. Treat
    empty / ``None`` results uniformly so callers can branch on a single
    falsy check.
    """
    if result is None:
        return None
    return getattr(result, "value", result)


def _as_int(result: Any) -> int | None:
    """Unwrap a scalar storage read to ``int``, or ``None`` when absent.

    Subtensor stores absent numeric hyperparameters as empty rather than zero,
    and a zero read means something different from an unread one (a zero tempo
    is a subnet that never steps), so the two must not collapse together.
    """
    value = _unwrap_substrate_value(result)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _receipt_uint(value: Any) -> int:
    """Reject lossy/coerced evidence: SCALE integer storage must decode as int."""
    value = _unwrap_substrate_value(value)
    if type(value) is not int or value < 0:
        raise ValueError("invalid unsigned emission evidence integer")
    return value
