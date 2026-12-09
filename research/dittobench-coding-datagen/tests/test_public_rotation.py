from __future__ import annotations

import pytest

from dittobench_coding_datagen.model import CorpusError
from dittobench_coding_datagen.private_group import (
    PrivateGroupArm,
)
from dittobench_coding_datagen.public_rotation import (
    DatasetRotation,
    rotate_dataset_partition,
    rotate_seed_for_version,
)

# Golden vectors recomputed independently from the Go generator
# (research/dittobench-datagen/protocol/epoch.go, RotateSeedForVersion). If either
# implementation drifts these must be updated together, and a drift means a
# historical rotation would no longer reproduce.
_SEED_VECTORS = {
    (0, 2): 7960286522194355700,
    (0, 3): 487617019471545679,
    (1, 1): -1956407806741107680,
    (1, 2): -4689498862643123097,
    (1234567890123, 7): -2126205754726593004,
    (-1, 5): 5549181937935055082,
}

_TASKS = tuple(f"PUBLIC-V2-{index:02d}" for index in range(10))
_PARTITION_VECTORS = {
    1: ("PUBLIC-V2-00", "PUBLIC-V2-01", "PUBLIC-V2-02", "PUBLIC-V2-03"),
    2: ("PUBLIC-V2-03", "PUBLIC-V2-04", "PUBLIC-V2-06", "PUBLIC-V2-09"),
    3: ("PUBLIC-V2-03", "PUBLIC-V2-04", "PUBLIC-V2-08", "PUBLIC-V2-09"),
}


def test_rotate_seed_rejects_out_of_range_version() -> None:
    with pytest.raises(CorpusError, match="version"):
        rotate_seed_for_version(0, 0)
    with pytest.raises(CorpusError, match="version"):
        rotate_seed_for_version(0, (1 << 20) + 1)


def test_rotate_seed_rejects_non_integer_inputs() -> None:
    with pytest.raises(CorpusError, match="integers"):
        rotate_seed_for_version(True, 1)  # type: ignore[arg-type]
    with pytest.raises(CorpusError, match="integers"):
        rotate_seed_for_version(0, "2")  # type: ignore[arg-type]


def test_partition_is_stable_regardless_of_input_order() -> None:
    forward = rotate_dataset_partition(
        task_ids=_TASKS, base_seed=99, version=5, heldout_size=3
    )
    reversed_input = rotate_dataset_partition(
        task_ids=tuple(reversed(_TASKS)), base_seed=99, version=5, heldout_size=3
    )
    assert forward == reversed_input


def test_partition_rejects_degenerate_sizes() -> None:
    with pytest.raises(CorpusError, match="held-out size"):
        rotate_dataset_partition(
            task_ids=_TASKS, base_seed=1, version=1, heldout_size=0
        )
    with pytest.raises(CorpusError, match="held-out size"):
        rotate_dataset_partition(
            task_ids=_TASKS, base_seed=1, version=1, heldout_size=len(_TASKS)
        )


def test_partition_rejects_duplicate_task_ids() -> None:
    with pytest.raises(CorpusError, match="unique"):
        rotate_dataset_partition(
            task_ids=("A", "A", "B"), base_seed=1, version=1, heldout_size=1
        )


def test_dataset_rotation_dataclass_rejects_overlap() -> None:
    with pytest.raises(CorpusError, match="overlap"):
        DatasetRotation(
            version=1,
            rotated_seed=0,
            public_task_ids=("A", "B"),
            heldout_task_ids=("B", "C"),
        )


def _arms() -> tuple[PrivateGroupArm, ...]:
    return tuple(
        PrivateGroupArm(
            condition=condition,  # type: ignore[arg-type]
            memory_bundle_sha256=fill * 64,
            seeded_memory_bytes=4096,
            memory_volume_tier="medium",
        )
        for condition, fill in (
            ("v0_none", "0"),
            ("v1_relevant", "1"),
            ("v2_irrelevant", "2"),
            ("v3_stale_conflict", "3"),
            ("v4_current_override", "4"),
        )
    )
