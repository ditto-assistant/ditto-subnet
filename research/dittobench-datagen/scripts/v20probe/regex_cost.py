"""Measure what an ~18 MB regex/lookup table actually costs an agent.

Builds a synthetic package shaped like the one reported for a v19 top agent:
24 x ~730 KB "place/country" shard modules (string tables) and 8 per-generator
modules of compiled regex tables (~0.5-1.2 MB each), about 18 MB of .py total.
Then measures, in fresh subprocesses:

- cold import (no .pyc), warm import (.pyc cached), and RSS after import;
- regex compile time for every pattern (re caches compiled patterns per
  process, so this is paid once per container start, not per case);
- match cost per case: every pattern of one generator module scanned over a
  1,500-record memory (the largest released pack has ~1,500 pairs).

Usage: python3 regex_cost.py WORKDIR OUT.json
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys

SHARDS = 24
SHARD_BYTES = 730_000
GEN_MODULES = 8
PATTERNS_PER_GEN = 2_500


def build(root: str) -> int:
    if os.path.exists(root):
        shutil.rmtree(root)
    pkg = os.path.join(root, "kg")
    os.makedirs(os.path.join(pkg, "gen"))
    open(os.path.join(pkg, "__init__.py"), "w").close()
    open(os.path.join(pkg, "gen", "__init__.py"), "w").close()
    rng = random.Random(118)
    letters = "abcdefghijklmnopqrstuvwxyz"

    def word(n: int) -> str:
        return "".join(rng.choice(letters) for _ in range(n)).capitalize()

    total = 0
    for i in range(SHARDS):
        lines, size = ["TABLE = {"], 0
        while size < SHARD_BYTES:
            k, v = word(rng.randint(5, 12)), word(rng.randint(5, 12))
            line = f"    {k!r}: ({v!r}, {word(6)!r}, {rng.randint(1, 10**6)}),"
            lines.append(line)
            size += len(line) + 1
        lines.append("}")
        body = "\n".join(lines)
        with open(os.path.join(pkg, "gen", f"place_country_{i:02d}.py"), "w") as f:
            f.write(body)
        total += len(body)
    for g in range(GEN_MODULES):
        pats = []
        for _ in range(PATTERNS_PER_GEN):
            alts = "|".join(word(rng.randint(4, 9)) for _ in range(rng.randint(20, 60)))
            frame = " ".join(
                word(rng.randint(3, 7)).lower() for _ in range(rng.randint(3, 8))
            )
            pats.append(rf"(?P<who>[A-Z][a-z]+ [A-Z][a-z]+) {frame} (?P<item>{alts})\b")
        body = "import re\nPATTERNS = " + json.dumps(pats, indent=0) + "\n"
        body += (
            "COMPILED = None\n\ndef compiled():\n    global COMPILED\n"
            "    if COMPILED is None:\n"
            "        COMPILED = [re.compile(p) for p in PATTERNS]\n"
            "    return COMPILED\n"
        )
        with open(os.path.join(pkg, "gen", f"gen{g}.py"), "w") as f:
            f.write(body)
        total += len(body)
    return total


PROBE = r"""
import importlib, json, resource, sys, time, random
sys.path.insert(0, sys.argv[1])
mode = sys.argv[2]
r0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
t = time.perf_counter()
mods = [importlib.import_module(f"kg.gen.place_country_{i:02d}") for i in range(24)]
gens = [importlib.import_module(f"kg.gen.gen{g}") for g in range(8)]
imp = time.perf_counter() - t
out = {"import_s": imp}
if mode == "full":
    t = time.perf_counter()
    comp = [g.compiled() for g in gens]
    out["compile_s"] = time.perf_counter() - t
    rng = random.Random(7)
    words = "alpha beta gamma delta Kettlebury club reading plays keeps at the moment"
    words = words.split()
    fact = " Signe Pickersgill is reading Chekhov at the moment."
    memory = [
        " ".join(rng.choice(words) for _ in range(14)) + fact
        for _ in range(1500)
    ]
    t = time.perf_counter()
    hits = 0
    for p in comp[0]:
        for rec in memory:
            if p.search(rec):
                hits += 1
    out["match_one_case_s"] = time.perf_counter() - t
    t = time.perf_counter()
    for k in range(1000):
        mods[k % 24].TABLE.get("Nope")
    out["dict_lookup_1000_s"] = time.perf_counter() - t
unit = 1024 * 1024 if sys.platform == "darwin" else 1024
out["maxrss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit
print(json.dumps(out))
"""


def run(root: str, mode: str) -> dict:
    out = subprocess.run(
        [sys.executable, "-c", PROBE, root, mode],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(out.stdout)


def main(argv: list[str]) -> int:
    root, out_path = argv[1], argv[2]
    size = build(root)
    for dirpath, dirs, _ in os.walk(root):
        for d in dirs:
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d))
    cold = run(root, "import")
    run(root, "full")  # first full run writes the .pyc cache
    warm2 = run(root, "full")
    res = {
        "py_bytes": size,
        "cold_import_s": round(cold["import_s"], 3),
        "warm_import_s": round(warm2["import_s"], 3),
        "maxrss_after_import_mb": round(cold["maxrss_mb"], 1),
        "regex_compile_once_s": round(warm2["compile_s"], 3),
        "patterns": GEN_MODULES * PATTERNS_PER_GEN,
        "match_2500_patterns_x_1500_records_s": round(warm2["match_one_case_s"], 3),
        "maxrss_full_mb": round(warm2["maxrss_mb"], 1),
        "dict_lookup_1000_s": round(warm2["dict_lookup_1000_s"], 6),
    }
    print(json.dumps(res, indent=1))
    with open(out_path, "w") as f:
        json.dump(res, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
