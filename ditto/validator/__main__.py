"""Validator worker entrypoint: ``python -m ditto.validator``.

Wires config -> signing key -> HTTP clients -> ChainClient -> the sweep loop,
and drains cleanly on SIGTERM/SIGINT (systemd / pm2 stop). Runs as a singleton
process per validator hotkey — never as part of the API server, and never more
than one instance per hotkey (double weight submission).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from contextlib import AsyncExitStack
from typing import Any, Protocol

import httpx

from ditto.api_models.coding import CodingCapabilityCertificationReceipt
from ditto.api_models.coding_certification_leases import (
    CodingCertificationLeaseResponse,
)
from ditto.chain import ChainConfig, create_chain_client
from ditto.system_health import SystemMetricsCollector
from ditto.validator.coding_canary import CodingCanaryWorker
from ditto.validator.coding_canary_runtime import CodingCanaryRuntime
from ditto.validator.coding_executor_canary import CodingExecutorConnectivityCanary
from ditto.validator.coding_publication import CodingPublicationClient
from ditto.validator.coding_supervisor import (
    CodingExecutorTLSConfig,
    CodingSupervisorRuntime,
    create_coding_executor_http_client,
)
from ditto.validator.coding_worker import CodingShadowWorker
from ditto.validator.config import ValidatorConfig, parse_validator_config_from_env
from ditto.validator.dittobench import DittobenchClient
from ditto.validator.liveness import LivenessWatchdog, install_task_dump_signal
from ditto.validator.platform import PlatformClient
from ditto.validator.signing import load_validator_keypair, sign_coding_certification
from ditto.validator.stack_health import StackHealthCollector
from ditto.validator.telemetry import (
    build_telemetry,
    parse_telemetry_config_from_env,
)
from ditto.validator.update_control import (
    bootstrap_should_start_drained,
    mark_bootstrap_resumed,
    write_update_state,
)
from ditto.validator.worker import (
    PlatformGeneratorLedgerSource,
    PlatformModelContextLedgerSource,
    PlatformModelTrainingLedgerSource,
    PlatformRouterLedgerSource,
    ValidatorWorker,
)

logger = logging.getLogger(__name__)


def _install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    stop: asyncio.Event,
    drain_requested: asyncio.Event,
    *,
    persist_bootstrap_resume: bool,
) -> None:
    for sig in (signal.SIGTERM, signal.SIGINT):
        # add_signal_handler is unavailable on non-Unix loops.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    # The repo-owned updater uses USR1/USR2 only after verifying the running
    # image's update-protocol label. USR1 stops new work; USR2 cancels a timed-
    # out drain without restarting or losing the active lease.
    with contextlib.suppress(NotImplementedError, AttributeError):
        loop.add_signal_handler(signal.SIGUSR1, drain_requested.set)

        def resume() -> None:
            if persist_bootstrap_resume and not mark_bootstrap_resumed():
                return
            drain_requested.clear()

        loop.add_signal_handler(signal.SIGUSR2, resume)
    # USR1/USR2 belong to the updater, so the live task dump uses SIGQUIT.
    install_task_dump_signal(loop)


async def _amain() -> int:
    stop = asyncio.Event()
    drain_requested = asyncio.Event()
    bootstrap_enabled = os.environ.get(
        "VALIDATOR_START_DRAINED", "false"
    ).strip().lower() in {
        "1",
        "true",
        "yes",
    }
    bootstrap_drain_pending = bootstrap_should_start_drained(bootstrap_enabled)
    if bootstrap_drain_pending:
        drain_requested.set()
    _install_signal_handlers(
        asyncio.get_running_loop(),
        stop,
        drain_requested,
        persist_bootstrap_resume=bootstrap_enabled,
    )
    # Install USR1/USR2 before publishing any updater-visible state. Otherwise
    # a check racing slow config or wallet loading could hit Unix's default
    # SIGUSR1 action and terminate PID 1.
    write_update_state("starting")
    config = parse_validator_config_from_env()
    if config.coding_executor_connectivity_canary_enabled:
        try:
            await _run_coding_executor_connectivity_canary(config)
        finally:
            write_update_state("stopping")
        logger.info("coding executor connectivity canary passed")
        return 0
    keypair = load_validator_keypair(config)
    logger.info(
        "validator worker starting hotkey=%s netuid=%d run_size=%s dittobench=%s",
        config.validator_hotkey,
        config.netuid,
        config.run_size,
        config.dittobench_api_url,
    )

    # Optional public telemetry (wandb). Off by default; a disabled instance is
    # a cheap no-op. Built once and shared by whichever weight mode runs.
    telemetry = build_telemetry(
        parse_telemetry_config_from_env(),
        validator_hotkey=config.validator_hotkey,
        netuid=config.netuid,
    )

    try:
        async with httpx.AsyncClient(timeout=config.http_timeout_seconds) as http:
            platform = PlatformClient(config, http, keypair)
            dittobench = DittobenchClient(config, http)

            # Every validator both scores and sets weights, so it always runs a
            # Pylon identity client. One token authorizes both the put_weights
            # write and the open-access permit self-check.
            chain_config = ChainConfig(
                pylon_url=config.pylon_url,
                netuid=config.netuid,
                identity_name=config.pylon_identity_name,
                identity_token=config.pylon_token,
                open_access_token=config.pylon_token,
                subtensor_network=config.subtensor_network,
            )
            logger.info("weight mode: Pylon identity (put_weights)")
            async with create_chain_client(chain_config) as chain:
                coding_canary: CodingCanaryWorker | None = None
                if config.coding_canary_enabled:

                    def _sign_canary_receipt(
                        lease: CodingCertificationLeaseResponse,
                        receipt: CodingCapabilityCertificationReceipt,
                    ) -> str:
                        return sign_coding_certification(
                            keypair,
                            validator_hotkey=config.validator_hotkey,
                            agent_id=lease.authority.agent_id,
                            bench_version=lease.authority.bench_version,
                            lease_id=lease.authority.lease_id,
                            screened_image_sha256=lease.authority.screened_image_sha256,
                            receipt=receipt,
                        )

                    coding_canary = CodingCanaryWorker(
                        platform=platform,
                        runtime=CodingCanaryRuntime(config, http),
                        sign_receipt=_sign_canary_receipt,
                        poll_seconds=config.coding_canary_poll_seconds,
                    )
                    logger.info("coding canary worker enabled")
                # Router-track compute-destination seam. Default-off: unless
                # VALIDATOR_ROUTER_LEDGER_READ_ENABLED is set the worker keeps its
                # EmptyRouterLedgerSource, so the fold is byte-identical to v1.
                # When on, read the shadow ledger the offloaded scorer publishes;
                # PlatformRouterLedgerSource is fail-closed (any error -> empty
                # ledger), and the track stays shadow so this changes no chain
                # output, only which ledger the zero-weighted router fold measures.
                router_ledger_source = (
                    PlatformRouterLedgerSource(read=platform.get_router_ledger)
                    if config.router_ledger_read_enabled
                    else None
                )
                # Generator-competition track: same default-off read seam. The
                # track is SHADOW at 0 bps, so reading changes no chain output.
                generator_ledger_source = (
                    PlatformGeneratorLedgerSource(read=platform.get_generator_ledger)
                    if config.generator_ledger_read_enabled
                    else None
                )
                # model_context (CPM) track: SHADOW at 0 bps (contract
                # docs/research/cpm/competition-v1.md section 7). Reading folds
                # and logs the ledger; it changes no chain output.
                model_context_ledger_source = (
                    PlatformModelContextLedgerSource(
                        read=platform.get_model_context_ledger
                    )
                    if config.model_context_ledger_read_enabled
                    else None
                )
                model_training_ledger_source = (
                    PlatformModelTrainingLedgerSource(
                        read=platform.get_model_training_ledger
                    )
                    if config.model_training_ledger_read_enabled
                    else None
                )
                worker = ValidatorWorker(
                    config=config,
                    platform=platform,
                    dittobench=dittobench,
                    chain=chain,
                    keypair=keypair,
                    telemetry=telemetry,
                    system_metrics=SystemMetricsCollector(),
                    stack_health=StackHealthCollector(config, http),
                    after_score=(
                        coding_canary.offer if coding_canary is not None else None
                    ),
                    router_ledger_source=router_ledger_source,
                    generator_ledger_source=generator_ledger_source,
                    model_context_ledger_source=model_context_ledger_source,
                    model_training_ledger_source=model_training_ledger_source,
                )
                async with AsyncExitStack() as coding_resources:
                    coding_worker = await _create_coding_shadow_worker(
                        config=config,
                        platform=platform,
                        keypair=keypair,
                        resources=coding_resources,
                    )
                    _apply_ditto_logging()  # re-assert: bittensor has initialised

                    async def run_ordinary_worker() -> None:
                        watchdog = LivenessWatchdog(
                            loop=asyncio.get_running_loop(),
                            age_seconds=worker.heartbeat_attempt_age_seconds,
                            timeout_seconds=config.liveness_watchdog_seconds,
                        )
                        watchdog.start()
                        try:
                            await worker.run_forever(
                                stop,
                                drain_requested=drain_requested,
                                bootstrap_resume=(
                                    mark_bootstrap_resumed
                                    if bootstrap_drain_pending
                                    else None
                                ),
                                extra_busy=_extra_busy(coding_worker, coding_canary),
                            )
                        finally:
                            watchdog.stop()

                    extras: list[tuple[str, _ExtraWorker]] = []
                    if coding_worker is not None:
                        extras.append(("validator-coding-shadow-worker", coding_worker))
                    if coding_canary is not None:
                        extras.append(("validator-coding-canary-worker", coding_canary))
                    try:
                        if not extras:
                            await run_ordinary_worker()
                        else:
                            async with asyncio.TaskGroup() as group:
                                group.create_task(
                                    run_ordinary_worker(),
                                    name="validator-ordinary-worker",
                                )
                                for name, extra_worker in extras:
                                    group.create_task(
                                        extra_worker.run_forever(
                                            stop,
                                            drain_requested=drain_requested,
                                        ),
                                        name=name,
                                    )
                    finally:
                        stop.set()
    finally:
        write_update_state("stopping")
        telemetry.close()
    logger.info("validator worker stopped")
    return 0


async def _create_coding_shadow_worker(
    *,
    config: ValidatorConfig,
    platform: PlatformClient,
    keypair: Any,
    resources: AsyncExitStack,
) -> CodingShadowWorker | None:
    if not config.coding_shadow_enabled:
        return None
    if config.coding_shadow_run_id is None:  # pragma: no cover - config guard
        raise RuntimeError("shadow coding run fence is unavailable")

    coding_http: httpx.AsyncClient
    executor_base_url: str | None = None
    client_keypair: Any | None = None
    validator_hotkey: str | None = None
    if config.coding_executor_remote_enabled:
        executor_client = create_coding_executor_http_client(
            _coding_executor_tls_config(config)
        )
        coding_http = await resources.enter_async_context(executor_client)
        executor_base_url = config.coding_executor_base_url
        client_keypair = keypair
        validator_hotkey = config.validator_hotkey
    else:
        coding_http = await resources.enter_async_context(
            httpx.AsyncClient(
                timeout=config.http_timeout_seconds,
                trust_env=False,
            )
        )

    publication = CodingPublicationClient(
        base_url=config.dittobench_api_url,
        control_token=config.dittobench_control_token,
        client=coding_http,
        keypair=client_keypair,
        validator_hotkey=validator_hotkey,
        executor_base_url=executor_base_url,
    )
    coding_runtime = CodingSupervisorRuntime(
        config,
        coding_http,
        platform,
        keypair=client_keypair,
        executor_base_url=executor_base_url,
    )
    worker = CodingShadowWorker(
        platform=platform,
        runtime=coding_runtime,
        publication=publication,
        instance_id=config.coding_shadow_instance_id,
        run_row_id=config.coding_shadow_run_id,
        poll_seconds=config.coding_shadow_poll_seconds,
    )
    logger.info(
        "shadow coding worker enabled instance=%s run=%s executor=%s",
        config.coding_shadow_instance_id,
        config.coding_shadow_run_id,
        "remote" if config.coding_executor_remote_enabled else "local",
    )
    return worker


async def _run_coding_executor_connectivity_canary(config: ValidatorConfig) -> None:
    client = create_coding_executor_http_client(_coding_executor_tls_config(config))
    async with client as canary_http:
        await CodingExecutorConnectivityCanary(
            base_url=config.coding_executor_base_url,
            client=canary_http,
        ).probe()


def _coding_executor_tls_config(config: ValidatorConfig) -> CodingExecutorTLSConfig:
    return CodingExecutorTLSConfig(
        ca_path=config.coding_executor_ca_path,
        client_cert_path=config.coding_executor_client_cert_path,
        client_key_path=config.coding_executor_client_key_path,
        timeout_seconds=config.coding_executor_timeout_seconds,
    )


class _ExtraWorker(Protocol):
    busy: bool

    async def run_forever(
        self,
        stop: asyncio.Event,
        *,
        drain_requested: asyncio.Event,
    ) -> None: ...


def _extra_busy(
    coding_worker: CodingShadowWorker | None,
    coding_canary: CodingCanaryWorker | None,
):
    if coding_worker is None and coding_canary is None:
        return None

    def _busy() -> bool:
        return (coding_worker is not None and coding_worker.busy) or (
            coding_canary is not None and coding_canary.busy
        )

    return _busy


def _apply_ditto_logging() -> None:
    """Make the worker's own log lines visible, and keep them visible.

    bittensor takes over Python logging when it initialises (lazily, on first
    chain/SDK use): it clamps the level of *every logger that already exists* —
    including ``ditto.validator.worker`` and friends — to WARNING, which silently
    swallows the INFO lines we rely on (queue sweeps, per-agent scores, weight
    submissions). Setting only the parent ``ditto`` level does not help, because
    a child's own WARNING level filters the record before it can propagate up.

    So: give the ``ditto`` tree its own handler + level (overridable via
    ``VALIDATOR_LOG_LEVEL``, default INFO) with propagation off, and reset every
    existing ``ditto.*`` child to NOTSET so it inherits that level again. This is
    idempotent and must be called **again after bittensor has initialised** (see
    the calls guarding ``run_forever``) to undo bittensor's clamp.
    """
    level_name = os.environ.get("VALIDATOR_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    log_format = "%(asctime)s %(levelname)s %(name)s %(message)s"
    fmt = logging.Formatter(log_format)
    logging.basicConfig(level=level, format=log_format)
    ditto_logger = logging.getLogger("ditto")
    ditto_logger.setLevel(level)
    ditto_logger.propagate = False
    if not any(getattr(h, "_ditto_handler", False) for h in ditto_logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(fmt)
        handler._ditto_handler = True  # type: ignore[attr-defined]
        ditto_logger.addHandler(handler)
    # Undo any per-child level clamp (e.g. bittensor's) so children inherit
    # ``ditto`` (INFO) rather than a stale WARNING set behind our back.
    for name, child in logging.Logger.manager.loggerDict.items():
        if name.startswith("ditto.") and isinstance(child, logging.Logger):
            child.setLevel(logging.NOTSET)
            child.disabled = False


def main() -> None:
    _apply_ditto_logging()
    raise SystemExit(asyncio.run(_amain()))


if __name__ == "__main__":
    main()
