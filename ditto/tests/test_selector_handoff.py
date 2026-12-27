"""Real separate POSIX users, durable delivery recovery and bounded pagination.

Root-only controls run inside a disposable Linux QA container, never install
host users or permissions. Other platforms still run schema/default-off tests.
SQLite uses its actual FULL/WAL mode; crash tests inject boundaries, not power loss.
"""

import hashlib
import json
import os
import sqlite3
import sys
import traceback
from dataclasses import replace
from pathlib import Path

import pytest

from ditto.tests.test_activity_observer import MCP, Chain, fixture, h
from ditto.treasury.activity_export import write_selector_snapshot
from ditto.treasury.activity_observer import (
    ObservationUnavailable,
    observer_tick,
)
from ditto.treasury.collector import canonical
from ditto.treasury.selector_handoff import (
    SelectorChainUnavailable,
    SelectorHandoff,
    SelectorPublisher,
    digest,
    run_publisher,
    selection,
    validate_page,
)

PUBLISHER, OBSERVER, GROUP = 10001, 10002, 10003


def as_user(uid, function):
    """Fork without changing the test runner's identity; bounded JSON result."""
    reader, writer = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(reader)
        try:
            os.setgroups([GROUP])
            os.setgid(GROUP)
            os.setuid(uid)
            result = {"ok": function()}
        except BaseException:
            result = {"error": traceback.format_exc()}
        raw = json.dumps(result).encode()
        if len(raw) > 60000:
            raw = b'{"error":"child result exceeds bound"}'
        with os.fdopen(writer, "wb") as output:
            output.write(raw)
        os._exit(0)
    os.close(writer)
    with os.fdopen(reader, "rb") as source:
        raw = source.read(60001)
    _, status = os.waitpid(child, 0)
    assert status == 0 and len(raw) <= 60000
    body = json.loads(raw)
    assert "error" not in body, body.get("error")
    return body["ok"]


@pytest.fixture
def spool(tmp_path):
    if sys.platform != "linux" or os.geteuid() != 0:
        pytest.skip("actual cross-user spool requires disposable root Linux container")
    # Only ephemeral test ancestors inside the container, no host users/dirs.
    for path in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
        path.chmod(0o755)
    config, settings = fixture()
    handoff = SelectorHandoff(
        str(tmp_path / "outbox"),
        str(tmp_path / "acks"),
        PUBLISHER,
        OBSERVER,
        GROUP,
        config.approval.policy.collector_policy_digest,
        max_pending_pages=2,
    )
    for name, owner, mode in (
        ("outbox", PUBLISHER, 0o750),
        ("acks", OBSERVER, 0o750),
        ("publisher", PUBLISHER, 0o700),
        ("observer", OBSERVER, 0o700),
    ):
        path = tmp_path / name
        path.mkdir(mode=mode)
        os.chown(path, owner, GROUP)
    journal = tmp_path / "publisher/journal.sqlite"
    with sqlite3.connect(journal) as db:
        db.executescript(
            "CREATE TABLE pin(digest,role); CREATE TABLE operations("
            "id INTEGER PRIMARY KEY,role,state,source_block,bucket,amount,"
            "settlement_json,signed_json,call_json);"
        )
        db.execute(
            "INSERT INTO pin VALUES(?,'transfer')", (handoff.collector_policy_digest,)
        )
    journal.chmod(0o600)
    os.chown(journal, PUBLISHER, GROUP)
    return tmp_path, handoff, replace(config, selector_handoff=handoff), settings


def add_rows(spool, count, *, start=1, state="finalized"):
    root, _, _, _ = spool
    with sqlite3.connect(root / "publisher/journal.sqlite") as db:
        for i in range(start, start + count):
            db.execute(
                "INSERT INTO operations VALUES(?,'transfer',?,?,'gamma',25,?,?,?)",
                (
                    i,
                    state,
                    120 + i,
                    canonical(
                        {
                            "status": "finalized",
                            "block": 130 + i,
                            "block_hash": h(130 + i),
                            "extrinsic_index": 0,
                            "extrinsic_hash": h(i),
                        }
                    ),
                    "PRIVATE_SIGNED_PAYLOAD",
                    "PRIVATE_CALL_PAYLOAD",
                ),
            )


def refresh_snapshot(spool):
    root, handoff, _, _ = spool

    def snapshot():
        with sqlite3.connect(root / "publisher/journal.sqlite") as db:
            write_selector_snapshot(
                db,
                root / "publisher/selector-snapshot.db",
                type("Policy", (), {"digest": handoff.collector_policy_digest})(),
            )

    if os.geteuid() == PUBLISHER:
        return snapshot()
    return as_user(PUBLISHER, snapshot)


def publish(spool, *, initialize=False):
    root, handoff, _, _ = spool
    refresh_snapshot(spool)

    def tick():
        publisher = SelectorPublisher(
            root / "publisher/state.sqlite", handoff, initialize=initialize
        )
        try:
            return publisher.tick(root / "publisher/selector-snapshot.db", lambda _: 9)
        finally:
            publisher.close()

    return as_user(PUBLISHER, tick)


def observe(
    spool, *, initialize=False, unknown_at=None, bad_ack=False, deliveries=None
):
    root, _, config, settings = spool
    if deliveries is not None:
        config = replace(config, max_deliveries=deliveries)

    def tick():
        class Uncertain(MCP):
            def call(self, name, arguments):
                if name == "record_treasury_receipt" and len(self.calls) == unknown_at:
                    self.unknown_once = True
                return super().call(name, arguments)

        chain = Chain(config)
        chain.height = 119
        mcp = Uncertain(config, settings)
        mcp.bad_ack = bad_ack
        try:
            result = observer_tick(
                config,
                state_path=root / "observer/queue.sqlite",
                transfer_journal=None,
                chain=chain,
                mcp=mcp,
                initialize_selector_state=initialize,
            )
        except (ObservationUnavailable, ValueError) as exc:
            result = {"error": type(exc).__name__}
        return {**result, "calls": len(mcp.calls), "accepted": len(mcp.records)}

    return as_user(OBSERVER, tick)


def sample_page():
    row = {
        "stage": "service_distribution",
        "epoch_index": 9,
        "bucket_id": "gamma",
        "source_block": 120,
        "block": 130,
        "block_hash": h(130),
        "extrinsic_index": 0,
        "extrinsic_hash": h(130),
        "amount_atomic": 25,
        "reason": "Observe finalized collector distribution",
    }
    return {
        "version": 1,
        "policy": "a" * 64,
        "items": [{"operation": 1, "selection": row}],
    }


def test_allowlist_removes_private_fields_and_exact_content_identity():
    page = sample_page()
    config = SelectorHandoff("/outbox", "/acks", PUBLISHER, OBSERVER, GROUP, "a" * 64)
    row = page["items"][0]["selection"]
    assert selection({**row, "signed_json": "private"}) == row
    assert validate_page(page, config) == digest(page)
    page["items"].append(page["items"][0])
    with pytest.raises(ValueError, match="ordered"):
        validate_page(page, config)


@pytest.mark.parametrize(
    "key,value",
    [
        ("amount_atomic", True),
        ("amount_atomic", 2**53),
        ("source_block", 0),
        ("block_hash", "bad"),
        ("bucket_id", "../bad"),
    ],
)
def test_invalid_public_coordinates_refuse(key, value):
    row = sample_page()["items"][0]["selection"]
    with pytest.raises(ValueError):
        selection({**row, key: value})


def test_handoff_policy_and_legacy_queue_digest_are_immutable():
    config, _ = fixture()
    old_digest = hashlib.sha256(
        canonical(
            {
                "policy": config.approval.policy.digest,
                "settings": config.settings_checksum,
                "start_block": config.start_block,
            }
        ).encode()
    ).hexdigest()
    assert config.digest == old_digest
    handoff = SelectorHandoff(
        "/outbox",
        "/acks",
        PUBLISHER,
        OBSERVER,
        GROUP,
        config.approval.policy.collector_policy_digest,
    )
    assert replace(config, selector_handoff=handoff).digest != old_digest
    with pytest.raises(ValueError, match="policy differs"):
        replace(
            config, selector_handoff=replace(handoff, collector_policy_digest="a" * 64)
        )


def test_journal_and_public_handoff_cannot_be_combined_before_io():
    config, _ = fixture()
    handoff = SelectorHandoff(
        "/missing/outbox",
        "/missing/acks",
        PUBLISHER,
        OBSERVER,
        GROUP,
        config.approval.policy.collector_policy_digest,
    )
    with pytest.raises(ValueError, match="private transfer journal"):
        observer_tick(
            replace(config, selector_handoff=handoff),
            state_path=Path("/missing"),
            transfer_journal=Path("/private/journal"),
            chain=None,
            mcp=None,
        )


def test_publisher_backoff_cap_and_state_error_is_terminal():
    class Publisher:
        def recover(self):
            pass

    class Stop(Exception):
        pass

    sleeps = []

    def unavailable():
        raise SelectorChainUnavailable("test transport unavailable")

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 7:
            raise Stop()

    with pytest.raises(Stop):
        run_publisher(Publisher(), None, unavailable, sleep=sleep)
    assert sleeps == [15, 30, 60, 120, 240, 300, 300]
    with pytest.raises(SelectorChainUnavailable):
        run_publisher(Publisher(), None, unavailable, once=True, sleep=sleep)

    class Broken(Publisher):
        def recover(self):
            raise sqlite3.OperationalError("private state unavailable")

    with pytest.raises(sqlite3.OperationalError):
        run_publisher(Broken(), None, unavailable, sleep=sleep)
    assert len(sleeps) == 7
