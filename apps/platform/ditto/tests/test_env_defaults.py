"""Guard: a fresh checkout with no ``.env`` must be able to build the config.

This is the test that keeps ``ditto/tests/env_defaults.py`` honest. It does
not check that the suite happens to be green on *this* machine -- a machine
with ``.env`` exported would pass that trivially, which is exactly how the
gap went unnoticed. Instead it rebuilds the environment from scratch,
containing only what a pristine clone would have (nothing) plus what the
test layer promises to provide, and then runs every ``parse_*_from_env``
parser against it.

So if someone adds a newly-required environment variable to any config
parser and does not add a test default for it, this test fails and names
the variable, instead of eleven unrelated tests failing somewhere else with
a stack trace the next person has to triage from first principles.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import pytest

from ditto.api_server.datapipeline.config import parse_data_pipeline_config_from_env
from ditto.api_server.embedding.config import parse_embedding_config_from_env
from ditto.api_server.pricing.config import parse_pricing_config_from_env
from ditto.api_server.storage.models import parse_storage_config_from_env
from ditto.api_server.validator_names import parse_validator_names_config_from_env
from ditto.chain.models import parse_chain_config_from_env
from ditto.db.config import parse_postgres_config_from_env
from ditto.tests.env_defaults import (
    RUNTIME_PROVIDED_ENV,
    apply_test_env_defaults,
)

_WHERE_TO_FIX = (
    "Add a default for it to TEST_ENV_DEFAULTS in ditto/tests/env_defaults.py "
    "(test layer only -- do NOT give the production parser a fallback; a "
    "platform that boots on a placeholder is worse than a red test)."
)

# Each parser the app's boot path depends on. `parse_api_server_config_from_env`
# already calls most of these transitively, but naming them individually means
# a failure points at the parser that is missing a value rather than at the
# aggregate.
PARSERS: tuple[tuple[str, Callable[[], Any]], ...] = (
    ("postgres", parse_postgres_config_from_env),
    ("chain", parse_chain_config_from_env),
    ("storage", parse_storage_config_from_env),
    ("pricing", parse_pricing_config_from_env),
    ("embedding", parse_embedding_config_from_env),
    ("data pipeline", parse_data_pipeline_config_from_env),
    ("validator names", parse_validator_names_config_from_env),
)


@pytest.fixture
def pristine_env(worker_database: object) -> Iterator[None]:
    """``os.environ`` as a fresh clone would have it, plus the test defaults.

    Cleared to empty first, so a developer's ``.env`` or an exported shell
    variable cannot mask a missing default. ``POSTGRES_*`` is carried over
    from the live environment because the ``worker_database`` fixture -- not
    the static defaults -- is what supplies this xdist worker's own database
    address, and requesting that fixture is what guarantees it has run.
    """
    del worker_database
    carried = {
        name: os.environ[name] for name in RUNTIME_PROVIDED_ENV if name in os.environ
    }
    missing_runtime = [name for name in RUNTIME_PROVIDED_ENV if name not in carried]
    assert not missing_runtime, (
        f"the worker_database fixture did not export {missing_runtime} into "
        "os.environ; the per-worker database DSN is set in the "
        "`worker_database` fixture in ditto/tests/conftest.py"
    )
    with mock.patch.dict(os.environ, carried, clear=True):
        apply_test_env_defaults()
        yield
