from __future__ import annotations

from pathlib import Path

from test_public_staging import _intake

from dittobench_coding_datagen.public_pack_v2 import compile_public_v2_pack


def _pack(root: Path) -> Path:
    intake = _intake(root / "staging")
    pack = root / "pack"
    compile_public_v2_pack(staging_root=intake.parent, intake_path=intake, output=pack)
    return pack
