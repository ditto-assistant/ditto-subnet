"""Run a lookup-table extractor over packs and grade it with the production grader.

An extractor is a Python file exposing ``answer(pack: dict, case: dict) -> str``.
It is the offline stand-in for a regex-table agent: no model, no network, the
pack's visible memory only. The harness never hands it gold fields: each case
is stripped to what an agent sees (question, user, wave), and the pack keeps
only the memory waves.

Usage:
  python3 run_extractor.py EXTRACTOR.py V20PROBE_BIN OUT.json PACK.json [...]

Prints per-pack mean / solved and writes per-case scores to OUT.json.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

VISIBLE_CASE_FIELDS = ("id", "question", "user_id", "run_after_wave", "question_type")


def visible_view(pack: dict) -> tuple[dict, list[dict]]:
    """What an agent sees: memory up to each case's wave, and the question."""
    view = {
        "memory_waves": pack.get("memory_waves", []),
        "generator": {"name": pack.get("generator", {}).get("name", "")},
    }
    cases = [{k: c.get(k) for k in VISIBLE_CASE_FIELDS} for c in pack.get("cases", [])]
    return view, cases


def load_extractor(path: str):
    spec = importlib.util.spec_from_file_location("extractor_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def grade(probe: str, pack_path: str, answers: dict) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(answers, f)
        tmp = f.name
    try:
        out = subprocess.run(
            [probe, "grade", pack_path, tmp], check=True, capture_output=True, text=True
        )
        return json.loads(out.stdout)
    finally:
        os.unlink(tmp)


def main(argv: list[str]) -> int:
    ext_path, probe, out_path, packs = argv[1], argv[2], argv[3], argv[4:]
    t0 = time.perf_counter()
    mod = load_extractor(ext_path)
    load_s = time.perf_counter() - t0
    result = {
        "extractor": os.path.basename(ext_path),
        "load_seconds": round(load_s, 4),
        "packs": {},
    }
    for pp in packs:
        with open(pp, encoding="utf-8") as f:
            pack = json.load(f)
        view, cases = visible_view(pack)
        answers, t1 = {}, time.perf_counter()
        for c in cases:
            try:
                a = mod.answer(view, c)
            except Exception as e:  # an extractor crash is a wrong answer
                a = ""
                print(
                    f"  {c['id']}: extractor error {type(e).__name__}: {e}",
                    file=sys.stderr,
                )
            answers[c["id"]] = a if isinstance(a, str) else ""
        per_case_ms = (time.perf_counter() - t1) * 1000 / max(1, len(cases))
        g = grade(probe, pp, answers)
        result["packs"][os.path.basename(pp)] = {
            "mean": round(g["mean"], 4),
            "solved": g["solved"],
            "n": g["n"],
            "ms_per_case": round(per_case_ms, 3),
            "cases": g["cases"],
            "answers": answers,
        }
        print(
            f"{os.path.basename(pp)}: mean={g['mean']:.3f} "
            f"solved={g['solved']}/{g['n']} {per_case_ms:.2f} ms/case"
        )
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
