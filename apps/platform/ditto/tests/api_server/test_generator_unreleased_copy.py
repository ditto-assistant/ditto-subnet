"""SN-520: generator unreleased-copy hold, one-paid-entry flag, and fetch audit."""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import tarfile
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.generator import (
    CLEAR_COPY_HOLD_CONFIRMATION,
    GeneratorBuildResult,
    GeneratorCompetitionSettings,
    GeneratorResultRequest,
    GeneratorSeedOutput,
    ValidationCaseRef,
    ValidationReport,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.generator_competition import (
    DEFAULT_SETTINGS,
    record_result,
    settings_from_row,
)
from ditto.api_server.generator_rounds import select_round_columns
from ditto.api_server.generator_unreleased_copy import (
    COMMON_OWNER_FLOOR,
    KIND_FILE_HASH,
    IndexedGenerator,
    attach_generator_evidence,
    canonical_generator_owners,
    evaluate_generator,
    extract_file_items,
    extract_generator_items,
    generator_hold_reason,
    should_skip_path,
)
from ditto.db.models import (
    ArtifactFetchAudit,
    GeneratorCompetitionSettingsRevision,
    GeneratorDistinctiveItems,
    GeneratorRun,
    GeneratorSourceRelease,
    GeneratorSubmission,
    GeneratorUnreleasedCopySignal,
    OwnerAttestation,
)
from ditto.db.queries.artifact_fetch_audit import (
    ARTIFACT_FETCH_AUDIT_DROPS_TOTAL,
    AUDIT_WRITE_FAILED,
    ENDPOINT_ADMIN_GENERATOR_SOURCE_FILES,
    ENDPOINT_GENERATOR_SCORER_WORK,
    record_artifact_fetch,
)
from ditto.db.queries.generator import (
    current_probe_epoch,
    lock_next_runnable_submission,
)
from ditto.db.queries.generator_unreleased_copy import (
    _BACKFILL_BATCH,
    ensure_generator_items_indexed,
    evaluate_and_record_generator_copy,
    index_generator_keys,
    index_submission_bytes,
    load_generator_signal_context,
    prepare_submission_index,
    score_generator_signal,
    store_generator_items,
)

_T0 = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_SCORER_TOKEN = "test-scorer-token-at-least-32-characters"
_ADMIN_HEADERS = {
    "Authorization": f"Bearer {_ADMIN_TOKEN}",
    "X-Admin-Actor": "operator@example.com",
}
_SCORER_HEADERS = {"Authorization": f"Bearer {_SCORER_TOKEN}"}

_GO_MOD = "module example.com/synthgen\n\ngo 1.23\n"

# Synthetic custom PRNG + family files with zero real miner identifiers.
_PCG_FILE = """package synth

// Deterministic PRNG state for synthetic benchmark fixtures.
type PcgStream struct {
\tstate uint64
\tinc   uint64
}

func NewPcgStream(seedHi, seedLo uint64) *PcgStream {
\tp := &PcgStream{state: 0, inc: (seedLo << 1) | 1}
\tp.NextUint32()
\tp.state += seedHi ^ 0x9e3779b97f4a7c15
\tp.NextUint32()
\treturn p
}

func (p *PcgStream) NextUint32() uint32 {
\told := p.state
\tp.state = old*6364136223846793005 + p.inc
\txorshifted := uint32(((old >> 18) ^ old) >> 27)
\trot := uint32(old >> 59)
\treturn (xorshifted >> rot) | (xorshifted << ((-rot) & 31))
}

func (p *PcgStream) BoundedInt(limit int) int {
\tif limit <= 1 {
\t\treturn 0
\t}
\tthreshold := uint32(-limit) % uint32(limit)
\tfor {
\t\tr := p.NextUint32()
\t\tif r >= threshold {
\t\t\treturn int(r % uint32(limit))
\t\t}
\t}
}

func (p *PcgStream) PermuteIndices(count int) []int {
\tout := make([]int, count)
\tfor i := 0; i < count; i++ {
\t\tout[i] = i
\t}
\tfor i := count - 1; i > 0; i-- {
\t\tj := p.BoundedInt(i + 1)
\t\tout[i], out[j] = out[j], out[i]
\t}
\treturn out
}
"""

_FAMILIES_FILE = """package synth

import "fmt"

type LedgerEntry struct {
\tWarehouse string
\tBatchCode string
\tQuantity  int
\tPriority  int
}

func BuildDispatchCases(rng *PcgStream, count int) []string {
\twarehouses := []string{
\t\t"north-depot-alpha",
\t\t"south-depot-bravo",
\t\t"west-depot-charlie",
\t\t"east-depot-delta",
\t}
\tout := make([]string, 0, count)
\tfor idx := 0; idx < count; idx++ {
\t\tw := warehouses[rng.BoundedInt(len(warehouses))]
\t\tqty := 12 + rng.BoundedInt(89)
\t\tprio := 1 + rng.BoundedInt(5)
\t\tcode := fmt.Sprintf("BX-%04d-%02d", idx*17+qty, prio)
\t\tif qty > 60 && prio >= 3 {
\t\t\tcode = fmt.Sprintf("HX-%04d-%02d", idx*19+qty, prio)
\t\t}
\t\tentry := LedgerEntry{
\t\t\tWarehouse: w,
\t\t\tBatchCode: code,
\t\t\tQuantity:  qty,
\t\t\tPriority:  prio,
\t\t}
\t\tprompt := fmt.Sprintf(
\t\t\t"Confirm dispatch manifest %s from %s with %d crates tier %d now.",
\t\t\tentry.BatchCode, entry.Warehouse, entry.Quantity, entry.Priority,
\t\t)
\t\tout = append(out, prompt)
\t}
\treturn out
}
"""

_MAIN_FILE = """package main

import (
\t"encoding/json"
\t"fmt"
\t"os"
)

func main() {
\tvar payload map[string]any
\tif err := json.NewDecoder(os.Stdin).Decode(&payload); err != nil {
\t\tfmt.Fprintln(os.Stderr, "synthetic generator decode failed:", err)
\t\tos.Exit(1)
\t}
\t_ = json.NewEncoder(os.Stdout).Encode(payload)
}
"""

# Multi-file rename-only variant: renamed files, structs, methods, vars, labels.
_PCG_RENAMED = """package core

type RngEngine struct {
\tcur  uint64
\tstep uint64
}

func MakeRngEngine(hiVal, loVal uint64) *RngEngine {
\te := &RngEngine{cur: 0, step: (loVal << 1) | 1}
\te.Draw32()
\te.cur += hiVal ^ 0x9e3779b97f4a7c15
\te.Draw32()
\treturn e
}

func (e *RngEngine) Draw32() uint32 {
\tprev := e.cur
\te.cur = prev*6364136223846793005 + e.step
\tfolded := uint32(((prev >> 18) ^ prev) >> 27)
\tshift := uint32(prev >> 59)
\treturn (folded >> shift) | (folded << ((-shift) & 31))
}

func (e *RngEngine) RangeInt(bound int) int {
\tif bound <= 1 {
\t\treturn 0
\t}
\tcutoff := uint32(-bound) % uint32(bound)
\tfor {
\t\tval := e.Draw32()
\t\tif val >= cutoff {
\t\t\treturn int(val % uint32(bound))
\t\t}
\t}
}

func (e *RngEngine) ShuffleOrder(total int) []int {
\tarr := make([]int, total)
\tfor k := 0; k < total; k++ {
\t\tarr[k] = k
\t}
\tfor k := total - 1; k > 0; k-- {
\t\tm := e.RangeInt(k + 1)
\t\tarr[k], arr[m] = arr[m], arr[k]
\t}
\treturn arr
}
"""

_FAMILIES_RENAMED = """package core

import "fmt"

type ShipmentRow struct {
\tHub      string
\tLotTag   string
\tUnits    int
\tUrgency  int
}

func CreateRouteItems(eng *RngEngine, total int) []string {
\thubs := []string{
\t\t"hub-one-kilo",
\t\t"hub-two-lima",
\t\t"hub-three-mike",
\t\t"hub-four-november",
\t}
\tres := make([]string, 0, total)
\tfor pos := 0; pos < total; pos++ {
\t\th := hubs[eng.RangeInt(len(hubs))]
\t\tunits := 12 + eng.RangeInt(89)
\t\turg := 1 + eng.RangeInt(5)
\t\ttag := fmt.Sprintf("LT-%04d-%02d", pos*17+units, urg)
\t\tif units > 60 && urg >= 3 {
\t\t\ttag = fmt.Sprintf("PT-%04d-%02d", pos*19+units, urg)
\t\t}
\t\trow := ShipmentRow{
\t\t\tHub:     h,
\t\t\tLotTag:  tag,
\t\t\tUnits:   units,
\t\t\tUrgency: urg,
\t\t}
\t\tline := fmt.Sprintf(
\t\t\t"Verify parcel order %s at %s carrying %d boxes under urgency level %d today.",
\t\t\trow.LotTag, row.Hub, row.Units, row.Urgency,
\t\t)
\t\tres = append(res, line)
\t}
\treturn res
}
"""

_UNRELATED_FILE = """package original

import "math"

func ComputeTelemetryBuckets(samples []float64, factor float64) []float64 {
\tbuckets := make([]float64, len(samples))
\tvar running float64
\tfor idx, sample := range samples {
\t\trunning = running*0.85 + math.Sqrt(math.Abs(sample)+1.0)*factor
\t\tbuckets[idx] = math.Round(running*100.0) / 100.0
\t}
\treturn buckets
}
"""


def _tar(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, body in sorted(files.items()):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            info = tarfile.TarInfo(path)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _indexed(
    raw: bytes,
    owner: str,
    hours: float,
    *,
    released_hours: float | None = None,
    public_default: bool = False,
    hotkey: str = "",
) -> tuple[IndexedGenerator, dict]:
    extracted = extract_generator_items(raw)
    assert extracted is not None
    keys = frozenset(index_generator_keys(extracted))
    return (
        IndexedGenerator(
            submission_id=uuid4(),
            owner=owner,
            submitted_at=_T0 + timedelta(hours=hours),
            released_at=(
                None
                if released_hours is None
                else _T0 + timedelta(hours=released_hours)
            ),
            keys=keys,
            public_default=public_default,
            hotkey=hotkey or f"5{owner}",
            owner_key=f"coldkey:{owner}",
            status="active",
        ),
        extracted.items,
    )


# --- 1. Pure replay tests (all 5 required patterns + edge cases) ------------


def test_replay_cross_owner_near_clone_produces_hold_with_safe_reason() -> None:
    source_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    # Near-clone: identical pcg skeleton + families with minor edits.
    clone_raw = _tar(
        {
            "go.mod": "module example.com/clonegen\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "CX-"),
            "synth/extra.go": "package synth\n\nconst CloneVersion = 2\n",
        }
    )
    source, source_items = _indexed(source_raw, "owner-alpha", 0)
    clone, clone_items = _indexed(clone_raw, "owner-beta", 2)

    signal = evaluate_generator(clone, [source, clone])
    assert signal.flagged
    assert signal.top_score >= signal.threshold
    assert signal.matches[0].matched_submission_id == source.submission_id
    assert "file_hash" in signal.matches[0].shared_by_kind
    assert "line" in signal.matches[0].shared_by_kind

    evidenced = attach_generator_evidence(
        signal, clone_items, {source.submission_id: source_items}
    )
    assert evidenced.matches[0].items
    reason = generator_hold_reason(
        {
            "matches": [
                {
                    "items": [
                        {
                            "candidate": f"{i.candidate_path}:{i.candidate_line}",
                            "matched": f"{i.matched_path}:{i.matched_line}",
                        }
                        for i in evidenced.matches[0].items
                    ]
                }
            ]
        },
        top_score=signal.top_score,
        threshold=signal.threshold,
    )
    assert "hold, not a rejection" in reason.lower()
    assert str(source.submission_id) not in reason
    assert source.hotkey not in reason
    assert "synth/pcg.go:" in reason or "synth/families.go:" in reason


def test_replay_same_owner_twin_does_not_hold() -> None:
    raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    first, _ = _indexed(raw, "owner-same", 0, hotkey="5HotkeyOne")
    second, _ = _indexed(raw, "owner-same", 2, hotkey="5HotkeyTwo")
    signal = evaluate_generator(second, [first, second])
    assert not signal.flagged
    assert signal.matches == ()
    assert signal.compared_submission_count == 0


def test_replay_clone_of_publicly_released_base_does_not_hold() -> None:
    base_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    # Base released at hour 1; candidate uploaded at hour 3.
    base, _ = _indexed(base_raw, "owner-base", 0, released_hours=1)
    # Even with an unreleased fork at hour 2, all shared base code is released.
    unreleased_fork, _ = _indexed(base_raw, "owner-mid", 2)
    candidate, _ = _indexed(base_raw, "owner-cand", 3)

    signal = evaluate_generator(candidate, [base, unreleased_fork, candidate])
    assert not signal.flagged
    assert signal.top_score == 0.0
    assert signal.excluded["released_base"] > 0


def test_replay_starter_kit_and_vendor_only_overlap_does_not_hold() -> None:
    repo_root = Path(__file__).resolve().parents[5]
    kit_dir = repo_root / "miners" / "dittobench-generator-starter-kit"
    kit_files: dict[str, str | bytes] = {}
    for path in sorted(kit_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(kit_dir).as_posix()
            kit_files[rel] = path.read_bytes()

    vendor_blob = {
        "vendor/example.com/lib/helper.go": _PCG_FILE,
        "vendor/modules.txt": "# example.com/lib v0.1.0\n",
    }
    miner_a_raw = _tar(
        {
            **kit_files,
            **vendor_blob,
            "families/custom_a.go": _UNRELATED_FILE,
        }
    )
    miner_b_raw = _tar(
        {
            **kit_files,
            **vendor_blob,
            "families/custom_b.go": (
                "package customb\n\nfunc DistinctScore(x int) int { return x*7 + 3 }\n"
            ),
        }
    )
    miner_a, _ = _indexed(miner_a_raw, "owner-kit-a", 0)
    miner_b, _ = _indexed(miner_b_raw, "owner-kit-b", 2)

    signal = evaluate_generator(miner_b, [miner_a, miner_b])
    assert not signal.flagged
    assert signal.top_score == 0.0


def test_replay_multi_file_rename_only_variant_produces_hold() -> None:
    source_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    renamed_raw = _tar(
        {
            "go.mod": "module example.com/renamedgen\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "core/rng_engine.go": _PCG_RENAMED,
            "core/route_items.go": _FAMILIES_RENAMED,
        }
    )
    source, source_items = _indexed(source_raw, "owner-orig", 0)
    renamed, renamed_items = _indexed(renamed_raw, "owner-renamer", 2)

    signal = evaluate_generator(renamed, [source, renamed])
    assert signal.flagged, f"expected rename-only variant to flag, got {signal}"
    assert signal.matches[0].matched_submission_id == source.submission_id
    assert signal.matches[0].shared_by_kind.get("file_shape", 0) >= 2
    assert signal.matches[0].shared_by_kind.get("shape_win", 0) > 10
    evidenced = attach_generator_evidence(
        signal, renamed_items, {source.submission_id: source_items}
    )
    assert any(
        i.candidate_path == "core/rng_engine.go" and i.matched_path == "synth/pcg.go"
        for i in evidenced.matches[0].items
    )


def test_owner_held_first_and_common_idiom_floor_and_public_default_excluded() -> None:
    shared_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    # 1) Owner A held it first -> Owner B copies -> Owner A uploads v2 -> NO hold on A.
    a_v1, _ = _indexed(shared_raw, "owner-a", 0)
    b_copy, _ = _indexed(shared_raw, "owner-b", 1)
    a_v2, _ = _indexed(shared_raw, "owner-a", 2)
    assert not evaluate_generator(a_v2, [a_v1, b_copy, a_v2]).flagged

    # 2) Held by >= COMMON_OWNER_FLOOR other owners -> excluded as common idiom.
    prior_owners = [
        _indexed(shared_raw, f"common-owner-{i}", i)[0]
        for i in range(COMMON_OWNER_FLOOR)
    ]
    late_cand, _ = _indexed(shared_raw, "late-owner", COMMON_OWNER_FLOOR + 1)
    common_sig = evaluate_generator(late_cand, [*prior_owners, late_cand])
    assert not common_sig.flagged
    assert common_sig.excluded["common"] > 0

    # 3) Public default generator is always excluded.
    pub_default, _ = _indexed(shared_raw, "public-default", 0, public_default=True)
    miner_other, _ = _indexed(shared_raw, "other-owner", 1)
    miner_cand, _ = _indexed(shared_raw, "cand-owner", 2)
    default_sig = evaluate_generator(miner_cand, [pub_default, miner_other, miner_cand])
    assert not default_sig.flagged
    assert default_sig.excluded["public_default"] > 0


def test_canonical_generator_owners_unions_coldkeys_and_attested_links() -> None:
    s1, s2, s3, s4 = uuid4(), uuid4(), uuid4(), uuid4()
    owners = canonical_generator_owners(
        [
            (s1, "5HotA", "coldkey:CK1"),
            (s2, "5HotB", "coldkey:CK1"),  # same coldkey
            (s3, "5HotC", "coldkey:CK2"),  # linked via attestation
            (s4, "5HotD", "coldkey:CK3"),  # distinct unlinked owner
        ],
        links=[("5HotB", "5HotC")],
    )
    assert owners[s1] == owners[s2] == owners[s3]
    assert owners[s4] != owners[s1]


# --- 2. Settings flags & DB / HTTP qualification hold lifecycle -------------


def _install(app: FastAPI, session_maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        generator_scorer_token=_SCORER_TOKEN,
    )

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _seed_submission(
    session: AsyncSession,
    *,
    raw: bytes,
    hotkey: str,
    owner_key: str,
    submitted_at: datetime,
    status: str = "active",
    qualified_at: datetime | None = None,
    public_default: bool = False,
    name: str | None = None,
    index: bool = True,
) -> GeneratorSubmission:
    sub = GeneratorSubmission(
        submission_id=uuid4(),
        miner_hotkey=hotkey,
        owner_key=owner_key,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        tree_sha256=hashlib.sha256(raw + b":tree").hexdigest(),
        source_bytes=raw,
        size_bytes=len(raw),
        module="example.com/synth",
        go_version="1.23",
        file_count=4,
        status=status,
        attempts=0,
        next_run_at=submitted_at,
        submitted_at=submitted_at,
        updated_at=submitted_at,
        qualified_at=qualified_at,
        public_default=public_default,
        name=name,
    )
    session.add(sub)
    await session.flush()
    if index:
        await index_submission_bytes(
            session, submission_id=sub.submission_id, source_bytes=raw
        )
    return sub


def _qualify_request(
    sub: GeneratorSubmission,
    run: GeneratorRun,
    *,
    probe_seed: str,
    probe_prefix: str,
) -> GeneratorResultRequest:
    cases = [
        ValidationCaseRef(
            case_id=f"c-{i}",
            fingerprint=hashlib.sha256(f"{probe_prefix}:{i}".encode()).hexdigest(),
        )
        for i in range(run.cases_per_seed)
    ]
    return GeneratorResultRequest(
        lease_id=sub.lease_id,  # type: ignore[arg-type]
        run_id=run.run_id,
        submission_id=sub.submission_id,
        source_sha256=sub.source_sha256,
        scorer_version="test-scorer-1",
        sandbox="docker",
        build=GeneratorBuildResult(ok=True, binary_sha256="a" * 64, duration_ms=10),
        deterministic=True,
        seeds=[
            GeneratorSeedOutput(
                seed=seed,
                pack_sha256="b" * 64,
                validation=ValidationReport(
                    valid=True,
                    pack_sha256="b" * 64,
                    case_count=len(cases),
                    pair_count=len(cases),
                    cases=cases,
                ),
                duration_ms=5,
            )
            for seed in run.seeds
        ],
        probe=GeneratorSeedOutput(
            seed=probe_seed,
            pack_sha256="c" * 64,
            validation=ValidationReport(
                valid=True,
                pack_sha256="c" * 64,
                case_count=len(cases),
                pair_count=len(cases),
                cases=cases,
            ),
            duration_ms=5,
        ),
    )


async def _qualify_submission(
    session: AsyncSession,
    sub: GeneratorSubmission,
    *,
    settings: GeneratorCompetitionSettings,
    revision: int,
    probe_prefix: str,
    now: datetime,
):
    probe = await current_probe_epoch(session)
    assert probe is not None
    run = GeneratorRun(
        run_id=uuid4(),
        submission_id=sub.submission_id,
        attempt=1,
        seeds=["1" * 64, "2" * 64],
        probe_epoch=probe.epoch,
        cases_per_seed=settings.cases_per_seed,
        panel=[],
        settings_revision=revision,
        status="leased",
        leased_at=now - timedelta(minutes=1),
    )
    session.add(run)
    sub.lease_id = uuid4()
    sub.lease_run_id = run.run_id
    sub.lease_expires_at = now + timedelta(hours=1)
    await session.flush()
    req = _qualify_request(sub, run, probe_seed=probe.seed, probe_prefix=probe_prefix)
    return await record_result(session, sub, run, req, probe_seed=probe.seed, now=now)


async def test_new_settings_flags_default_off_and_backcompat(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    assert DEFAULT_SETTINGS.unreleased_copy_mode == "off"
    assert DEFAULT_SETTINGS.unreleased_copy_threshold == 40.0
    assert DEFAULT_SETTINGS.one_paid_entry_per_operator is False

    # A legacy revision JSON lacking the new fields decodes with default-off values.
    legacy_dict = DEFAULT_SETTINGS.model_dump(mode="json")
    legacy_dict.pop("unreleased_copy_mode")
    legacy_dict.pop("unreleased_copy_threshold")
    legacy_dict.pop("one_paid_entry_per_operator")
    legacy_row = GeneratorCompetitionSettingsRevision(
        revision=1,
        parent_revision=0,
        scope="*",
        settings=legacy_dict,
        checksum="0" * 64,
        reason="legacy revision",
        actor="operator",
        created_at=_T0,
    )
    decoded, valid = settings_from_row(legacy_row)
    assert valid is True
    assert decoded.unreleased_copy_mode == "off"
    assert decoded.unreleased_copy_threshold == 40.0
    assert decoded.one_paid_entry_per_operator is False

    # Admin settings write validates strict booleans and persists the new fields.
    _install(app, session_maker)
    current = (
        await client.get(
            "/api/v1/admin/generator-competition/settings", headers=_ADMIN_HEADERS
        )
    ).json()
    base_settings = current["effective"]["settings"]
    bad = await client.post(
        "/api/v1/admin/generator-competition/settings",
        headers=_ADMIN_HEADERS,
        json={
            "expected_revision": current["effective"]["revision"],
            "settings": {**base_settings, "one_paid_entry_per_operator": "true"},
            "reason": "invalid non-bool test",
            "actor": "operator@example.com",
            "confirmation": "APPLY GENERATOR COMPETITION OFF",
        },
    )
    assert bad.status_code == 422

    ok = await client.post(
        "/api/v1/admin/generator-competition/settings",
        headers=_ADMIN_HEADERS,
        json={
            "expected_revision": current["effective"]["revision"],
            "settings": {
                **base_settings,
                "mode": "shadow",
                "unreleased_copy_mode": "shadow",
                "unreleased_copy_threshold": 45.0,
                "one_paid_entry_per_operator": False,
            },
            "reason": "enable shadow generator copy check",
            "actor": "operator@example.com",
            "confirmation": "APPLY GENERATOR COMPETITION SHADOW",
            "override_scorer_capability": True,
        },
    )
    assert ok.status_code == 200, ok.text
    saved = ok.json()["settings"]
    assert saved["unreleased_copy_mode"] == "shadow"
    assert saved["unreleased_copy_threshold"] == 45.0
    assert saved["one_paid_entry_per_operator"] is False


async def test_qualification_enforce_holds_never_rejects_and_backroom_reads(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    enforce_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="enforce",
        unreleased_copy_threshold=40.0,
    )
    source_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    clone_raw = _tar(
        {
            "go.mod": "module example.com/clonegen\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "DX-"),
        }
    )
    renamed_raw = _tar(
        {
            "go.mod": "module example.com/renamedgen\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "core/rng_engine.go": _PCG_RENAMED,
            "core/route_items.go": _FAMILIES_RENAMED,
        }
    )
    rotated_raw = _tar(
        {
            "go.mod": "module example.com/rotatedgen\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "RX-"),
        }
    )

    async with session_maker() as session, session.begin():
        rev = GeneratorCompetitionSettingsRevision(
            parent_revision=0,
            scope="*",
            settings=enforce_settings.model_dump(mode="json"),
            checksum="1" * 64,
            reason="enable generator unreleased-copy enforce",
            actor="operator@example.com",
        )
        session.add(rev)
        await session.flush()
        rev_id = rev.revision

        source = await _seed_submission(
            session,
            raw=source_raw,
            hotkey="5SynthOwnerA",
            owner_key="coldkey:CK-A",
            submitted_at=_T0,
            qualified_at=_T0 + timedelta(minutes=5),
            name="synth-source",
        )
        # Superseded earlier submission on clone's hotkey: must NOT be restored on hold.
        prior_superseded = await _seed_submission(
            session,
            raw=_tar(
                {"go.mod": _GO_MOD, "main.go": _MAIN_FILE, "orig.go": _UNRELATED_FILE}
            ),
            hotkey="5SynthOwnerB",
            owner_key="coldkey:CK-B",
            submitted_at=_T0 - timedelta(hours=2),
            status="superseded",
        )
        clone = await _seed_submission(
            session,
            raw=clone_raw,
            hotkey="5SynthOwnerB",
            owner_key="coldkey:CK-B",
            submitted_at=_T0 + timedelta(hours=1),
            name="synth-clone",
        )
        renamed = await _seed_submission(
            session,
            raw=renamed_raw,
            hotkey="5SynthOwnerC",
            owner_key="coldkey:CK-C",
            submitted_at=_T0 + timedelta(hours=2),
            name="synth-renamed",
        )
        # Multi-hotkey rotation across an unlinked coldkey -> also produces a hold.
        rotated = await _seed_submission(
            session,
            raw=rotated_raw,
            hotkey="5SynthOwnerRot",
            owner_key="coldkey:CK-ROT",
            submitted_at=_T0 + timedelta(hours=3),
            name="synth-rotated",
        )
        # Same-owner twin (via attested hotkey link) -> NO hold.
        same_owner_twin = await _seed_submission(
            session,
            raw=_tar(
                {
                    "go.mod": "module example.com/twingen\n\ngo 1.23\n",
                    "main.go": _MAIN_FILE,
                    "synth/pcg.go": _PCG_FILE,
                    "synth/families.go": _FAMILIES_FILE.replace("BX-", "TX-"),
                }
            ),
            hotkey="5SynthOwnerALinked",
            owner_key="coldkey:CK-A-ALT",
            submitted_at=_T0 + timedelta(hours=4),
            name="synth-twin",
        )
        from ditto.api_server.attestation import expected_netuid

        lo, hi = sorted(("5SynthOwnerA", "5SynthOwnerALinked"))
        session.add(
            OwnerAttestation(
                netuid=expected_netuid(),
                hotkey_lo=lo,
                hotkey_hi=hi,
                nonce=uuid4(),
                issued_at=_T0,
                lo_key_kind="hotkey",
                lo_signer=lo,
                lo_signature="00" * 64,
                hi_key_kind="hotkey",
                hi_signer=hi,
                hi_signature="00" * 64,
                created_at=_T0,
            )
        )
        await session.flush()

        # Qualify each candidate with distinct probe outputs (no behavioral probe copy).
        clone_res = await _qualify_submission(
            session,
            clone,
            settings=enforce_settings,
            revision=rev_id,
            probe_prefix="clone",
            now=_T0 + timedelta(hours=1, minutes=10),
        )
        renamed_res = await _qualify_submission(
            session,
            renamed,
            settings=enforce_settings,
            revision=rev_id,
            probe_prefix="renamed",
            now=_T0 + timedelta(hours=2, minutes=10),
        )
        rotated_res = await _qualify_submission(
            session,
            rotated,
            settings=enforce_settings,
            revision=rev_id,
            probe_prefix="rotated",
            now=_T0 + timedelta(hours=3, minutes=10),
        )
        twin_res = await _qualify_submission(
            session,
            same_owner_twin,
            settings=enforce_settings,
            revision=rev_id,
            probe_prefix="twin",
            now=_T0 + timedelta(hours=4, minutes=10),
        )
        clone_id = clone.submission_id
        source_id = source.submission_id
        prior_id = prior_superseded.submission_id
        renamed_id = renamed.submission_id
        rotated_id = rotated.submission_id
        twin_id = same_owner_twin.submission_id

    # Cross-owner clone, renamed variant, and rotation produce HOLDS, never rejects.
    for res in (clone_res, renamed_res, rotated_res):
        assert res.status == "qualified"
        assert res.outcome == "unreleased_copy_hold"
        assert res.submission_status == "active"  # NEVER rejected

    # Same-owner attested twin qualifies cleanly with no hold!
    assert twin_res.outcome == "qualified"
    assert twin_res.submission_status == "active"

    async with session_maker() as session:
        clone_row = await session.get(GeneratorSubmission, clone_id)
        prior_row = await session.get(GeneratorSubmission, prior_id)
        twin_row = await session.get(GeneratorSubmission, twin_id)
        assert clone_row is not None and clone_row.status == "active"
        assert clone_row.copy_held_at is not None
        assert clone_row.qualified_at is None
        assert clone_row.copy_hold_matched_submission_id == source_id
        assert str(source_id) not in (clone_row.copy_hold_reason or "")
        # Superseded submission was NOT restored: clone was held, not rejected.
        assert prior_row is not None and prior_row.status == "superseded"
        assert twin_row is not None and twin_row.qualified_at is not None
        assert twin_row.copy_held_at is None

        # Held submissions are NOT re-leased and NOT selected for round columns.
        next_runnable = await lock_next_runnable_submission(
            session, now=_T0 + timedelta(hours=5)
        )
        assert next_runnable is None
        selection = await select_round_columns(session, enforce_settings)
        seated_ids = {UUID(c["submission_id"]) for c in selection.columns}
        assert clone_id not in seated_ids
        assert renamed_id not in seated_ids
        assert rotated_id not in seated_ids
        assert source_id in seated_ids

    # Backroom read visibility: list & get generator copy signals!
    listed = await client.get(
        "/api/v1/admin/generator-competition/unreleased-copy/signals",
        headers=_ADMIN_HEADERS,
    )
    assert listed.status_code == 200, listed.text
    list_body = listed.json()
    assert list_body["total"] == 3
    flagged_ids = {item["submission_id"] for item in list_body["items"]}
    assert flagged_ids == {str(clone_id), str(renamed_id), str(rotated_id)}
    assert list_body["coverage"]["held"] == 3
    assert list_body["effective_mode"] == "enforce"

    detail = await client.get(
        f"/api/v1/admin/generator-competition/unreleased-copy/submissions/{clone_id}",
        params={"live": "true"},
        headers=_ADMIN_HEADERS,
    )
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["copy_held"] is True
    assert detail_body["recorded"]["flagged"] is True
    assert detail_body["recorded"]["enforcement"]["outcome"] == "held"
    assert detail_body["live"]["flagged"] is True
    assert detail_body["recorded"]["matches"][0]["submission_id"] == str(source_id)
    assert len(detail_body["recorded"]["matches"][0]["items"]) > 0

    # Submission detail also exposes hold state cleanly.
    sub_detail = await client.get(
        f"/api/v1/admin/generator-competition/submissions/{clone_id}",
        headers=_ADMIN_HEADERS,
    )
    assert sub_detail.status_code == 200, sub_detail.text
    assert sub_detail.json()["summary"]["copy_held"] is True
    assert sub_detail.json()["copy_hold_matched_submission_id"] == str(source_id)

    # Operator clears the hold -> becomes qualified immediately!
    cleared = await client.post(
        f"/api/v1/admin/generator-competition/submissions/{clone_id}/clear-copy-hold",
        headers=_ADMIN_HEADERS,
        json={
            "expected_status": "active",
            "reason": "operator verified independent provenance",
            "actor": "operator@example.com",
            "confirmation": CLEAR_COPY_HOLD_CONFIRMATION,
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["summary"]["copy_held"] is False
    assert cleared.json()["summary"]["qualified_at"] is not None
    assert cleared.json()["copy_hold_cleared_by"] == "operator@example.com"


async def test_qualification_shadow_mode_records_without_holding(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    shadow_settings = GeneratorCompetitionSettings(
        mode="shadow",
        unreleased_copy_mode="shadow",
        unreleased_copy_threshold=40.0,
    )
    source_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    clone_raw = _tar(
        {
            "go.mod": "module example.com/shadowclone\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "SX-"),
        }
    )
    async with session_maker() as session, session.begin():
        rev = GeneratorCompetitionSettingsRevision(
            parent_revision=0,
            scope="*",
            settings=shadow_settings.model_dump(mode="json"),
            checksum="2" * 64,
            reason="enable shadow generator copy signal",
            actor="operator@example.com",
        )
        session.add(rev)
        await session.flush()
        await _seed_submission(
            session,
            raw=source_raw,
            hotkey="5ShadowSrc",
            owner_key="coldkey:SH-A",
            submitted_at=_T0,
            qualified_at=_T0,
        )
        clone = await _seed_submission(
            session,
            raw=clone_raw,
            hotkey="5ShadowClone",
            owner_key="coldkey:SH-B",
            submitted_at=_T0 + timedelta(hours=1),
        )
        res = await _qualify_submission(
            session,
            clone,
            settings=shadow_settings,
            revision=rev.revision,
            probe_prefix="shadow-clone",
            now=_T0 + timedelta(hours=1, minutes=5),
        )
        clone_id = clone.submission_id

    assert res.outcome == "qualified"
    async with session_maker() as session:
        row = await session.get(GeneratorSubmission, clone_id)
        sig = await session.get(GeneratorUnreleasedCopySignal, (clone_id, "guc1"))
        assert (
            row is not None
            and row.qualified_at is not None
            and row.copy_held_at is None
        )
        assert sig is not None and sig.mode == "shadow" and sig.flagged is True


async def test_publicly_released_generator_in_db_does_not_hold(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    enforce_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="enforce",
        unreleased_copy_threshold=40.0,
    )
    source_raw = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    clone_raw = _tar(
        {
            "go.mod": "module example.com/relclone\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "RC-"),
        }
    )
    async with session_maker() as session, session.begin():
        rev = GeneratorCompetitionSettingsRevision(
            parent_revision=0,
            scope="*",
            settings=enforce_settings.model_dump(mode="json"),
            checksum="3" * 64,
            reason="enforce for release test",
            actor="operator@example.com",
        )
        session.add(rev)
        await session.flush()
        src = await _seed_submission(
            session,
            raw=source_raw,
            hotkey="5ReleasedSrc",
            owner_key="coldkey:REL-A",
            submitted_at=_T0,
            qualified_at=_T0,
        )
        session.add(
            GeneratorSourceRelease(
                submission_id=src.submission_id,
                miner_hotkey=src.miner_hotkey,
                owner_key=src.owner_key,
                tree_sha256=src.tree_sha256,
                source_sha256=src.source_sha256,
                bench_version=16,
                first_season_id=uuid4(),
                last_season_id=uuid4(),
                seasons=1,
                embargo_hours=24,
                disclosure="after_embargo",
                release_at=_T0 + timedelta(minutes=30),
                released_at=_T0 + timedelta(minutes=30),
                updated_at=_T0 + timedelta(minutes=30),
            )
        )
        clone = await _seed_submission(
            session,
            raw=clone_raw,
            hotkey="5ReleasedFork",
            owner_key="coldkey:REL-B",
            submitted_at=_T0 + timedelta(hours=2),
        )
        res = await _qualify_submission(
            session,
            clone,
            settings=enforce_settings,
            revision=rev.revision,
            probe_prefix="rel-clone",
            now=_T0 + timedelta(hours=2, minutes=5),
        )
        clone_id = clone.submission_id

    assert res.outcome == "qualified"
    async with session_maker() as session:
        row = await session.get(GeneratorSubmission, clone_id)
        assert (
            row is not None
            and row.copy_held_at is None
            and row.qualified_at is not None
        )


# --- 3. Artifact fetch audit: scorer access, SHA indexing, drop observability


async def test_scorer_fetch_writes_audit_row_findable_by_sha_and_id(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Regression: challenge-scorer source fetches are audited and found by SHA."""
    _install(app, session_maker)
    settings = GeneratorCompetitionSettings(mode="shadow", cases_per_seed=16)
    archive = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
        }
    )
    sha = hashlib.sha256(archive).hexdigest()
    async with session_maker() as session, session.begin():
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=settings.model_dump(mode="json"),
                checksum="4" * 64,
                reason="open generator lane for audit test",
                actor="operator@example.com",
            )
        )
        sub = await _seed_submission(
            session,
            raw=archive,
            hotkey="5AuditMiner",
            owner_key="coldkey:AUD-1",
            submitted_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        sub_id = sub.submission_id

    leased = await client.get(
        "/api/v1/generator-scorer/work",
        params={
            "scorer_id": "scorer-host-01",
            "scorer_version": "1.2.3",
            "min_cases": 8,
            "max_cases": 80,
            "build_revision": "abcdef1234",
        },
        headers=_SCORER_HEADERS,
    )
    assert leased.status_code == 200, leased.text
    work = leased.json()["work"]
    assert work is not None
    assert work["submission_id"] == str(sub_id)
    assert base64.b64decode(work["source_base64"]) == archive

    # Also perform an admin source listing read on the same submission.
    files = await client.get(
        f"/api/v1/admin/generator-competition/submissions/{sub_id}/source-files",
        headers=_ADMIN_HEADERS,
    )
    assert files.status_code == 200, files.text

    # Query artifact fetch audit by SHA: must find BOTH the scorer lease AND admin read!
    by_sha = await client.get(
        "/api/v1/admin/artifact-fetch-audit",
        params={"artifact_sha256": sha},
        headers=_ADMIN_HEADERS,
    )
    assert by_sha.status_code == 200, by_sha.text
    body = by_sha.json()
    assert body["absence_proves_no_fetch"] is False
    assert body["artifact_sha256"] == sha
    assert str(sub_id) in body["agent_ids"]
    assert body["total"] == 2
    endpoints = [row["endpoint"] for row in body["rows"]]
    assert endpoints == [
        ENDPOINT_GENERATOR_SCORER_WORK,
        ENDPOINT_ADMIN_GENERATOR_SOURCE_FILES,
    ]
    scorer_row = body["rows"][0]
    assert scorer_row["requester_kind"] == "generator_scorer"
    assert scorer_row["requester_id"] == "scorer-host-01"
    assert scorer_row["requester_instance_id"] == "abcdef1234"
    assert scorer_row["lease_id"] == work["lease_id"]
    assert scorer_row["artifact_sha256"] == sha
    assert scorer_row["served_source"] is True

    # Query by generator submission_id also resolves artifact_sha256 cleanly.
    by_id = await client.get(
        "/api/v1/admin/artifact-fetch-audit",
        params={"agent_id": str(sub_id)},
        headers=_ADMIN_HEADERS,
    )
    assert by_id.status_code == 200, by_id.text
    assert by_id.json()["artifact_sha256"] == sha
    assert by_id.json()["total"] == 2


async def test_artifact_fetch_audit_drop_is_fail_open_and_observable(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _explode(**_kwargs: object) -> ArtifactFetchAudit:
        raise RuntimeError("simulated db outage")

    monkeypatch.setattr(
        "ditto.db.queries.artifact_fetch_audit.ArtifactFetchAudit", _explode
    )
    labels = {
        "endpoint": ENDPOINT_GENERATOR_SCORER_WORK,
        "requester_kind": "generator_scorer",
    }
    before = ARTIFACT_FETCH_AUDIT_DROPS_TOTAL.labels(**labels)._value.get()
    with caplog.at_level(logging.ERROR, logger="ditto.db.queries.artifact_fetch_audit"):
        async with session_maker() as session:
            ok = await record_artifact_fetch(
                session,
                agent_id=uuid4(),
                endpoint=ENDPOINT_GENERATOR_SCORER_WORK,
                requester_kind="generator_scorer",
                requester_id="scorer-host-01",
                artifact_sha256="f" * 64,
            )
    after = ARTIFACT_FETCH_AUDIT_DROPS_TOTAL.labels(**labels)._value.get()
    assert ok is False
    assert after == before + 1
    assert any(AUDIT_WRITE_FAILED in rec.getMessage() for rec in caplog.records)


def test_should_skip_path_preserves_leading_dot_directories() -> None:
    assert should_skip_path(".git/config") is True
    assert should_skip_path("./.git/config") is True
    assert should_skip_path("/.git/config") is True
    assert should_skip_path("././.git/hooks/pre-commit") is True
    assert should_skip_path(".venv/lib/helper.go") is True
    assert should_skip_path("./pkg/synth.go") is False
    assert should_skip_path("pkg/synth.go") is False

    # Archive with a dot-directory member (.git/config) must ignore it completely.
    clean_tar = _tar({"go.mod": _GO_MOD, "main.go": _MAIN_FILE, "a.go": _PCG_FILE})
    dirty_tar = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "a.go": _PCG_FILE,
            ".git/config": (
                "[core]\n\trepositoryformatversion = 0\n"
                '\turl = "secret-unique-token-xyz"\n'
            ),
        }
    )
    clean_items = extract_generator_items(clean_tar)
    dirty_items = extract_generator_items(dirty_tar)
    assert clean_items is not None
    assert dirty_items is not None
    assert set(clean_items.items) == set(dirty_items.items)


async def test_backfill_single_row_batch_and_indexed_overlap_counts(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    assert _BACKFILL_BATCH == 1
    _install(app, session_maker)

    raw_source = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    raw_unrelated_1 = _tar(
        {
            "go.mod": "module example.com/u1\n\ngo 1.23\n",
            "u1.go": _UNRELATED_FILE,
        }
    )
    raw_unrelated_2 = _tar(
        {
            "go.mod": "module example.com/u2\n\ngo 1.23\n",
            "u2.go": _UNRELATED_FILE.replace("ComputeTelemetryBuckets", "SmoothSignals")
            .replace("samples", "readings")
            .replace("0.85", "0.73"),
        }
    )
    raw_clone = _tar(
        {
            "go.mod": "module example.com/clonecheck\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "QX-"),
        }
    )

    async with session_maker() as session, session.begin():
        src = await _seed_submission(
            session,
            raw=raw_source,
            hotkey="5ScaleOwnerA",
            owner_key="coldkey:SC-A",
            submitted_at=_T0,
            index=False,
        )
        # Two completely unrelated earlier submissions from distinct other owners.
        u1 = await _seed_submission(
            session,
            raw=raw_unrelated_1,
            hotkey="5ScaleOwnerU1",
            owner_key="coldkey:SC-U1",
            submitted_at=_T0 + timedelta(minutes=10),
            index=False,
        )
        u2 = await _seed_submission(
            session,
            raw=raw_unrelated_2,
            hotkey="5ScaleOwnerU2",
            owner_key="coldkey:SC-U2",
            submitted_at=_T0 + timedelta(minutes=20),
            index=False,
        )
        # Same-owner earlier submission: must NOT count in compared_submission_count.
        await _seed_submission(
            session,
            raw=_tar(
                {
                    "go.mod": "module example.com/u3\n\ngo 1.23\n",
                    "main.go": _MAIN_FILE,
                    "u3.go": _UNRELATED_FILE.replace(
                        "ComputeTelemetryBuckets", "OwnPrior"
                    ),
                }
            ),
            hotkey="5ScaleOwnerClone",
            owner_key="coldkey:SC-CLONE",
            submitted_at=_T0 + timedelta(minutes=25),
            index=False,
        )
        # Unindexed candidate submission for live=true read check.
        clone = await _seed_submission(
            session,
            raw=raw_clone,
            hotkey="5ScaleOwnerClone",
            owner_key="coldkey:SC-CLONE",
            submitted_at=_T0 + timedelta(hours=1),
            index=False,
        )
        src_id, u1_id, u2_id, clone_id = (
            src.submission_id,
            u1.submission_id,
            u2.submission_id,
            clone.submission_id,
        )

    # live=true must NOT backfill unindexed rows.
    live_before = await client.get(
        f"/api/v1/admin/generator-competition/unreleased-copy/submissions/{clone_id}",
        params={"live": "true"},
        headers=_ADMIN_HEADERS,
    )
    assert live_before.status_code == 200, live_before.text
    live_body = live_before.json()
    assert live_body["live"] is None
    assert live_body["live_unavailable_reason"] is not None

    async with session_maker() as session:
        assert await session.get(GeneratorDistinctiveItems, clone_id) is None

    # Backfill processes all 5 unindexed submissions one archive at a time.
    async with session_maker() as session, session.begin():
        backfilled = await ensure_generator_items_indexed(
            session, up_to=_T0 + timedelta(hours=2)
        )
        assert backfilled == 5

    # Context loads ONLY overlapping rows (src), while compared_submission_count
    # still counts all 3 earlier other-owner unreleased submissions (src, u1, u2).
    async with session_maker() as session:
        clone_row = await session.get(GeneratorSubmission, clone_id)
        assert clone_row is not None
        ctx = await load_generator_signal_context(
            session, clone_row, ensure_indexed=False
        )
        assert ctx is not None
        loaded_ids = {o.submission_id for o in ctx.others}
        assert src_id in loaded_ids
        assert u1_id not in loaded_ids
        assert u2_id not in loaded_ids
        assert ctx.compared_submission_count == 3

        scored = await score_generator_signal(
            session, clone_row, threshold=40.0, ensure_indexed=False
        )
        assert scored is not None
        sig, _status = scored
        assert sig.flagged is True
        assert sig.compared_submission_count == 3
        assert sig.matches[0].matched_submission_id == src_id

    # After indexing, live=true returns the evaluation without mutating DB state.
    live_after = await client.get(
        f"/api/v1/admin/generator-competition/unreleased-copy/submissions/{clone_id}",
        params={"live": "true"},
        headers=_ADMIN_HEADERS,
    )
    assert live_after.status_code == 200, live_after.text
    after_body = live_after.json()
    assert after_body["live"] is not None
    assert after_body["live"]["flagged"] is True
    assert after_body["live"]["compared_submission_count"] == 3


async def test_prepare_and_store_submission_index_split(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    raw = _tar({"go.mod": _GO_MOD, "main.go": _MAIN_FILE, "synth/pcg.go": _PCG_FILE})
    keys, err = prepare_submission_index(raw)
    assert err is None
    assert keys is not None and len(keys) > 0

    bad_keys, bad_err = prepare_submission_index(b"not-a-tarball")
    assert bad_keys is None
    assert bad_err == "unreadable archive"

    async with session_maker() as session, session.begin():
        sub = await _seed_submission(
            session,
            raw=raw,
            hotkey="5PrepMiner",
            owner_key="coldkey:PREP-1",
            submitted_at=_T0,
            index=False,
        )
        await store_generator_items(
            session, submission_id=sub.submission_id, keys=keys, error=err
        )
        await session.flush()
        row = await session.get(GeneratorDistinctiveItems, sub.submission_id)
        assert row is not None
        assert row.error is None
        assert row.item_count == len(keys)
        assert list(row.item_keys) == keys


def test_non_go_file_hash_strips_comments_but_keeps_string_literals() -> None:
    def _file_hash(path: str, text: str) -> int:
        keys = [
            it.key
            for it in extract_file_items(path, text.encode("utf-8"))
            if it.kind == KIND_FILE_HASH
        ]
        assert len(keys) == 1
        return keys[0]

    py_base = (
        "# header comment one\n"
        "def build_cases(seed: int) -> list[str]:\n"
        '    marker = "# keep-hash-in-string"\n'
        "    items = [f'{marker}-{seed + i}' for i in range(4)]\n"
        "    return items  # trailing comment\n"
        "RESULT_LIMIT = 128\n"
    )
    py_comment_edit = (
        "# completely rewritten header comment\n"
        "def build_cases(seed: int) -> list[str]:\n"
        '    marker = "# keep-hash-in-string"\n'
        "    items = [f'{marker}-{seed + i}' for i in range(4)]\n"
        "    return items  # different trailing comment\n"
        "RESULT_LIMIT = 128\n"
    )
    py_string_edit = py_base.replace("# keep-hash-in-string", "# changed-in-string")
    assert _file_hash("helper.py", py_base) == _file_hash("helper.py", py_comment_edit)
    assert _file_hash("helper.py", py_base) != _file_hash("helper.py", py_string_edit)

    yaml_base = (
        "# top comment\n"
        "generator:\n"
        '  endpoint: "https://example.com/#frag"\n'
        "  batch_size: 32  # inline\n"
        "  retries: 5\n"
        "  timeout_seconds: 90\n"
    )
    yaml_comment_edit = (
        "# altered yaml comment\n"
        "generator:\n"
        '  endpoint: "https://example.com/#frag"\n'
        "  batch_size: 32  # changed inline\n"
        "  retries: 5\n"
        "  timeout_seconds: 90\n"
    )
    yaml_string_edit = yaml_base.replace("#frag", "#other")
    assert _file_hash("cfg.yaml", yaml_base) == _file_hash(
        "cfg.yaml", yaml_comment_edit
    )
    assert _file_hash("cfg.yaml", yaml_base) != _file_hash("cfg.yaml", yaml_string_edit)

    c_base = (
        "// lead comment\n"
        "static int make_prompt_id(int seed) {\n"
        '  const char *url = "https://example.com//keep/*literal*/";\n'
        "  int tag = seed * 7 + 13;\n"
        "  int suffix = seed % 5;\n"
        "  /* block comment */\n"
        "  return tag + suffix + (url[0] != 0);\n"
        "}\n"
    )
    c_comment_edit = (
        "// modified lead comment\n"
        "static int make_prompt_id(int seed) {\n"
        '  const char *url = "https://example.com//keep/*literal*/";\n'
        "  int tag = seed * 7 + 13;\n"
        "  int suffix = seed % 5;\n"
        "  /* rewritten block */\n"
        "  return tag + suffix + (url[0] != 0);\n"
        "}\n"
    )
    c_string_edit = c_base.replace("/*literal*/", "/*edited*/")
    assert _file_hash("helper.c", c_base) == _file_hash("helper.c", c_comment_edit)
    assert _file_hash("helper.c", c_base) != _file_hash("helper.c", c_string_edit)

    sql_base = (
        "-- top sql comment\n"
        "SELECT submission_id, owner_key\n"
        "FROM generator_submissions\n"
        "WHERE status = 'active--literal'\n"
        "  AND owner_key <> '/*keep-in-sql*/'\n"
        "ORDER BY submitted_at DESC; -- end comment\n"
    )
    sql_comment_edit = (
        "-- changed top sql comment\n"
        "SELECT submission_id, owner_key\n"
        "FROM generator_submissions\n"
        "WHERE status = 'active--literal'\n"
        "  AND owner_key <> '/*keep-in-sql*/'\n"
        "ORDER BY submitted_at DESC; -- different end\n"
    )
    sql_string_edit = sql_base.replace("active--literal", "active--changed")
    assert _file_hash("query.sql", sql_base) == _file_hash(
        "query.sql", sql_comment_edit
    )
    assert _file_hash("query.sql", sql_base) != _file_hash("query.sql", sql_string_edit)


async def test_locked_copy_check_defers_on_incomplete_index_and_preindexes_outside_lock(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    enforce_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="enforce",
        unreleased_copy_threshold=40.0,
    )
    raw_source = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    raw_clone = _tar(
        {
            "go.mod": "module example.com/coldclone\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "ZX-"),
        }
    )

    async with session_maker() as session, session.begin():
        rev = GeneratorCompetitionSettingsRevision(
            parent_revision=0,
            scope="*",
            settings=enforce_settings.model_dump(mode="json"),
            checksum="2" * 64,
            reason="cold backlog defer test",
            actor="operator@example.com",
        )
        session.add(rev)
        await session.flush()
        rev_id = rev.revision

        # Earlier submission is NOT indexed yet (cold backlog).
        src = await _seed_submission(
            session,
            raw=raw_source,
            hotkey="5ColdOwnerA",
            owner_key="coldkey:COLD-A",
            submitted_at=_T0,
            index=False,
        )
        clone = await _seed_submission(
            session,
            raw=raw_clone,
            hotkey="5ColdOwnerB",
            owner_key="coldkey:COLD-B",
            submitted_at=_T0 + timedelta(hours=1),
            index=True,
        )

        # Inside the locked path (ensure_indexed=False), refuse to score against
        # an incomplete index and do not drain the backlog.
        deferred = await evaluate_and_record_generator_copy(
            session,
            clone,
            settings=enforce_settings,
            now=_T0 + timedelta(hours=2),
            ensure_indexed=False,
        )
        assert deferred.outcome == "deferred:index_incomplete"
        assert deferred.held is False
        assert await session.get(GeneratorDistinctiveItems, src.submission_id) is None

        # Qualification (record_result) pre-indexes before acquiring the scoring
        # advisory lock, then places the expected copy hold.
        res = await _qualify_submission(
            session,
            clone,
            settings=enforce_settings,
            revision=rev_id,
            probe_prefix="cold-clone",
            now=_T0 + timedelta(hours=2),
        )
        assert res.outcome == "unreleased_copy_hold"
        assert clone.copy_held_at is not None
        assert clone.copy_hold_matched_submission_id == src.submission_id
        assert (
            await session.get(GeneratorDistinctiveItems, src.submission_id) is not None
        )


async def test_post_results_preindexes_leased_enforce_run_after_settings_turned_off(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    enforce_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="enforce",
        unreleased_copy_threshold=40.0,
    )
    off_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="off",
        unreleased_copy_threshold=40.0,
    )
    raw_source = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    raw_clone = _tar(
        {
            "go.mod": "module example.com/postresclone\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "PX-"),
        }
    )

    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        rev_enforce = GeneratorCompetitionSettingsRevision(
            parent_revision=0,
            scope="*",
            settings=enforce_settings.model_dump(mode="json"),
            checksum="3" * 64,
            reason="lease under enforce",
            actor="operator@example.com",
            created_at=now - timedelta(minutes=10),
        )
        session.add(rev_enforce)
        await session.flush()
        enforce_rev_id = rev_enforce.revision

        # Switch current settings back to unreleased_copy_mode="off" AFTER lease.
        rev_off = GeneratorCompetitionSettingsRevision(
            parent_revision=enforce_rev_id,
            scope="*",
            settings=off_settings.model_dump(mode="json"),
            checksum="4" * 64,
            reason="disable copy check after lease",
            actor="operator@example.com",
            created_at=now - timedelta(minutes=1),
        )
        session.add(rev_off)
        await session.flush()

        probe = await current_probe_epoch(session)
        assert probe is not None
        probe_seed = probe.seed

        # Unindexed earlier submission.
        src = await _seed_submission(
            session,
            raw=raw_source,
            hotkey="5SwitchOwnerA",
            owner_key="coldkey:SW-A",
            submitted_at=now - timedelta(hours=2),
            index=False,
        )
        clone = await _seed_submission(
            session,
            raw=raw_clone,
            hotkey="5SwitchOwnerB",
            owner_key="coldkey:SW-B",
            submitted_at=now - timedelta(hours=1),
            index=True,
        )
        run = GeneratorRun(
            run_id=uuid4(),
            submission_id=clone.submission_id,
            attempt=1,
            seeds=["1" * 64, "2" * 64],
            probe_epoch=probe.epoch,
            cases_per_seed=enforce_settings.cases_per_seed,
            panel=[],
            settings_revision=enforce_rev_id,
            status="leased",
            leased_at=now - timedelta(minutes=5),
        )
        session.add(run)
        clone.lease_id = uuid4()
        clone.lease_run_id = run.run_id
        clone.lease_expires_at = now + timedelta(hours=1)
        await session.flush()
        req = _qualify_request(
            clone, run, probe_seed=probe_seed, probe_prefix="sw-clone"
        )
        src_id, clone_id = src.submission_id, clone.submission_id

    # Verify ensure_generator_items_indexed runs BEFORE get_submission(for_update=True).
    from ditto.api_server.endpoints import generator_scorer as scorer_ep

    call_order: list[str] = []
    orig_index = scorer_ep.ensure_generator_items_indexed
    orig_get_sub = scorer_ep.get_submission

    async def _wrapped_index(*args: object, **kwargs: object) -> int:
        call_order.append("pre_index")
        return await orig_index(*args, **kwargs)  # type: ignore[arg-type]

    async def _wrapped_get_sub(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if kwargs.get("for_update"):
            call_order.append("lock_submission")
        return await orig_get_sub(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scorer_ep, "ensure_generator_items_indexed", _wrapped_index)
    monkeypatch.setattr(scorer_ep, "get_submission", _wrapped_get_sub)

    resp = await client.post(
        "/api/v1/generator-scorer/results",
        headers=_SCORER_HEADERS,
        json=req.model_dump(mode="json"),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["outcome"] == "unreleased_copy_hold"
    assert call_order[:2] == ["pre_index", "lock_submission"]

    async with session_maker() as session:
        assert await session.get(GeneratorDistinctiveItems, src_id) is not None
        refreshed = await session.get(GeneratorSubmission, clone_id)
        assert refreshed is not None
        assert refreshed.copy_held_at is not None
        assert refreshed.copy_hold_matched_submission_id == src_id


def test_migration_concurrent_index_retry_drops_invalid_leftover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util

    from sqlalchemy import exc as sa_exc

    mig_path = (
        Path(__file__).resolve().parents[3]
        / "alembic"
        / "versions"
        / "2026_12_02_add_generator_unreleased_copy_and_fetch_audit.py"
    )
    spec = importlib.util.spec_from_file_location("sn520_mig_test", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    monkeypatch.setattr(mig.time, "sleep", lambda _s: None)

    class _FakeOrig(Exception):
        sqlstate = "55P03"

    class _FakeResult:
        def __init__(self, state: bool | None) -> None:
            self._state = state

        def first(self) -> tuple[bool] | None:
            return None if self._state is None else (self._state,)

    class _FakeBind:
        def __init__(self) -> None:
            self.index_state: bool | None = None
            self.statements: list[str] = []
            self.create_calls = 0

        def execute(self, _sql: object, _params: dict[str, object]) -> _FakeResult:
            return _FakeResult(self.index_state)

        def exec_driver_sql(self, statement: str) -> None:
            self.statements.append(statement)
            if statement.startswith("CREATE INDEX CONCURRENTLY"):
                self.create_calls += 1
                if self.create_calls == 1:
                    self.index_state = False
                    raise sa_exc.OperationalError(statement, {}, _FakeOrig("timeout"))
                self.index_state = True
            elif statement.startswith("DROP INDEX CONCURRENTLY"):
                self.index_state = None

    bind = _FakeBind()
    mig._ensure_concurrent_index(
        bind,
        "artifact_fetch_audit_sha_idx",
        "ON artifact_fetch_audit (artifact_sha256)",
    )
    assert bind.index_state is True
    assert bind.create_calls == 2
    assert any(
        s.startswith("DROP INDEX CONCURRENTLY IF EXISTS artifact_fetch_audit_sha_idx")
        for s in bind.statements
    )


async def test_evaluate_defers_when_unindexed_submission_commits_mid_scoring(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto.db.queries import generator_unreleased_copy as guc_q

    enforce_settings = GeneratorCompetitionSettings(
        mode="enforce",
        unreleased_copy_mode="enforce",
        unreleased_copy_threshold=40.0,
    )
    raw_source = _tar(
        {
            "go.mod": _GO_MOD,
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE,
        }
    )
    raw_clone = _tar(
        {
            "go.mod": "module example.com/raceclone\n\ngo 1.23\n",
            "main.go": _MAIN_FILE,
            "synth/pcg.go": _PCG_FILE,
            "synth/families.go": _FAMILIES_FILE.replace("BX-", "RC-"),
        }
    )

    async with session_maker() as session, session.begin():
        clone = await _seed_submission(
            session,
            raw=raw_clone,
            hotkey="5RaceOwnerB",
            owner_key="coldkey:RACE-B",
            submitted_at=_T0 + timedelta(hours=1),
            index=True,
        )
        clone_id = clone.submission_id

    orig_score = guc_q.score_generator_signal

    async def _score_with_concurrent_commit(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        # Commit an eligible earlier unindexed submission on a separate
        # connection AFTER the initial completeness check passed.
        async with session_maker() as other_session, other_session.begin():
            await _seed_submission(
                other_session,
                raw=raw_source,
                hotkey="5RaceOwnerA",
                owner_key="coldkey:RACE-A",
                submitted_at=_T0,
                index=False,
            )
        return await orig_score(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(guc_q, "score_generator_signal", _score_with_concurrent_commit)

    async with session_maker() as session, session.begin():
        clone_row = await session.get(GeneratorSubmission, clone_id)
        assert clone_row is not None
        outcome = await evaluate_and_record_generator_copy(
            session,
            clone_row,
            settings=enforce_settings,
            now=_T0 + timedelta(hours=2),
            ensure_indexed=False,
        )
        assert outcome.outcome == "deferred:index_incomplete"
        assert outcome.held is False
        assert (
            await session.get(
                GeneratorUnreleasedCopySignal, (clone_id, guc_q.SIGNAL_VERSION)
            )
            is None
        )
