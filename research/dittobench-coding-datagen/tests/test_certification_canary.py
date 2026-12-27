from __future__ import annotations

import hashlib
from pathlib import Path

from legacy_pack import legacy_practice_pack

ROOT = Path(__file__).parents[1]
PACK = legacy_practice_pack()
MANIFEST = ROOT / "certification" / "v1" / "manifest.json"
LOCKED_POLICY = (
    ROOT.parents[1]
    / "packages"
    / "dittobench-coding-contract"
    / "testdata"
    / "coding_inference_policy_locked_v1.json"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
