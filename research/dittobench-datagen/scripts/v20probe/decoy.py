"""Seeded semantic decoys (bench v20 prototype, structural-attack counter).

Surface realization defeats extractors keyed on wording, but not extractors
keyed on *entity signatures*: "one person + one place in a note = the person
is a regular there". A decoy is a record with the same entity signature as a
real fact and a different meaning (never went, used to, turned it down,
someone else's tip). Only reading separates the two.

Decoys use fresh pseudo-values, so they can never coincide with a gold,
accepted or distractor value, and the gold is unchanged. The pack is then
re-validated with the production validator (v20probe validate) and any case
with an issue is dropped.

This prototype has decoy frames for "<Person> is a regular at <Name> <Kind>"
packs (lh2gen-style). In production the decoy is written by the realizer
model from the fact record itself ("rewrite this so it no longer asserts the
fact; keep the entities"), under the secret season seed, and verified by the
sampled equivalence audit in reverse (the decoy must NOT entail the fact).

Usage:
  place mode: python3 decoy.py SEED_HEX V20PROBE_BIN IN.json OUT.json [PER_CASE]
  item mode:  python3 decoy.py SEED_HEX V20PROBE_BIN IN.json OUT.json PER_CASE \
                  POOLS.json [DECOYS.json]
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import subprocess
import sys

import rewrite as rw
import skeleton as sk

FRAMES = [
    "{P} keeps meaning to try {V} {K} but has never actually been.",
    "A friend told {P} that {V} {K} is worth a look; {P} has not gone yet.",
    "Years ago {P} went to {V} {K} a lot, but that stopped long before this year.",
    "{P} walked past {V} {K} on Tuesday and decided against going in.",
    "Turns out {P} has never once set foot in {V} {K}.",
    "{P} was invited along to {V} {K} last week and said no thanks.",
    "{P} says {V} {K} is overrated and would rather not go.",
    "If {V} {K} ever reopens, {P} might give it a try.",
]

PLACE_KINDS = (
    "Hall|Cafe|Shop|Bar|Alley|Room|Bookshop|Pizzeria|Club|Gym|Pub|Bakery|Market"
    "|Cinema|Gallery|Library|Lane|Rink|Pool|House"
)
PERSON = re.compile(r"\b([A-Z][a-z]+ [A-Z][a-z]+)\b")

# Item-preference decoys (kinlist-style "Which two X does P like now?").
# Each frame names the person and an item of the asked category and does
# NOT assert that the person currently has/likes/does it.
ITEM_FRAMES = [
    "{P} was offered {V} at a party and politely turned it down.",
    "{P} has heard good things about {V} but has never tried it.",
    "{P}'s neighbour is mad about {V}; {P} could not care less.",
    "{P} tried {V} once, years back, and hated it.",
    "Someone asked {P} about {V} and got a blank look.",
    "{P} rolled their eyes when {V} came up at dinner.",
]


def item_decoys(
    pack: dict,
    seed: bytes,
    pools: dict,
    per_case: int,
    templates: dict | None = None,
    tag: str = "",
) -> tuple[int, int]:
    """Decoys whose value has the same type as the gold items.

    With ``templates`` ({"<tag>::<case id>": [frame, ...]}, frames holding
    {P} and {V}), each case's decoys are the model-written, record-derived
    rewrites of its own fact record (the production shape of M10); without
    them the generic ITEM_FRAMES are used.
    """
    text = " ".join(p["prompt"] for w in pack["memory_waves"] for p in w["pairs"])
    taken = set(re.findall(r"\b[A-Z][a-z]+\b", text))
    added = skipped = pid = 0
    for ci, c in enumerate(pack["cases"]):
        names = PERSON.findall(c["question"])
        items = c.get("answer_items") or []
        pool = next((v for v in pools.values() if any(i in v for i in items)), None)
        if not names:
            skipped += 1
            continue
        # Decoys land at seeded positions anywhere in the visible timeline,
        # before or after the real fact, so order carries no signal.
        last = min(int(c.get("run_after_wave") or 0), len(pack["memory_waves"]) - 1)
        for j in range(per_case):
            h = hmac.new(
                seed, f"idecoy/{c['id']}/{j}".encode(), hashlib.sha256
            ).digest()
            if (
                pool
            ):  # gold is a kept (lower-case or pool) value: decoy from the same pool
                fresh = [
                    v
                    for v in pool
                    if v not in text
                    and v not in c.get("distractor_answers", [])
                    and v not in items
                ]
                if not fresh:
                    continue
                value = fresh[int.from_bytes(h[2:6], "big") % len(fresh)]
            else:  # gold was renamed: decoy is a pseudo-name like it
                value = rw.pseudo_name(seed, 200000 + ci * 10 + j, taken)
            wave = pack["memory_waves"][h[3] % (last + 1)]
            anchor = wave["pairs"][h[1] % len(wave["pairs"])]
            frames = (templates or {}).get(f"{tag}::{c['id']}") or ITEM_FRAMES
            frame = (
                frames[j % len(frames)]
                if templates and f"{tag}::{c['id']}" in templates
                else frames[h[0] % len(frames)]
            )
            pid += 1
            wave["pairs"].append(
                {
                    "pair_id": f"dy{pid:04d}",
                    "session_id": anchor["session_id"],
                    "timestamp": anchor["timestamp"],
                    "prompt": frame.replace("{P}", names[0]).replace("{V}", value),
                    "response": "Noted.",
                }
            )
            c["distractor_answers"] = list(c.get("distractor_answers") or []) + [value]
            text += " " + value
            added += 1
    return added, skipped


def kinds_in(pack: dict) -> list[str]:
    """Capitalised place kinds as records write them ("Snooker Hall")."""
    text = " ".join(p["prompt"] for w in pack["memory_waves"] for p in w["pairs"])
    out = set()
    for m in re.finditer(
        r"\b[A-Z][a-z]+ ((?:[A-Z][a-z]+ )?(?:" + PLACE_KINDS + r"))\b",
        text,
    ):
        out.add(m.group(1))
    return sorted(out)


def case_kind(question: str, kinds: list[str]) -> str | None:
    q = question.lower()
    best = None
    for k in kinds:
        kl = k.lower()
        named = kl in q or kl + "s" in q or kl.rstrip("y") + "ies" in q
        if named and (best is None or len(k) > len(best)):
            best = k
    return best


def main(argv: list[str]) -> int:
    seed, probe, inp, out = bytes.fromhex(argv[1]), argv[2], argv[3], argv[4]
    per_case = int(argv[5]) if len(argv) > 5 else 2
    pack = sk.load(inp)
    if len(argv) > 6:
        # item mode: POOLS.json (category -> values from the public source)
        pools = sk.load(argv[6])
        templates = sk.load(argv[7]) if len(argv) > 7 else None
        tag = inp.rsplit("/", 1)[-1].split(".")[0]
        n_added, skipped = item_decoys(pack, seed, pools, per_case, templates, tag)
        return finish(pack, probe, out, n_added, skipped)
    kinds = kinds_in(pack)
    taken = set()
    for w in pack["memory_waves"]:
        for p in w["pairs"]:
            taken.update(re.findall(r"\b[A-Z][a-z]+\b", p["prompt"]))
    n_added, skipped = 0, 0
    pid = 0
    for ci, c in enumerate(pack["cases"]):
        names = PERSON.findall(c["question"])
        kind = case_kind(c["question"], kinds)
        if not names or not kind:
            skipped += 1
            continue
        person = names[0]
        # Decoys land at seeded positions anywhere in the visible timeline,
        # before or after the real fact, so order carries no signal.
        last = min(int(c.get("run_after_wave") or 0), len(pack["memory_waves"]) - 1)
        for j in range(per_case):
            h = hmac.new(seed, f"decoy/{c['id']}/{j}".encode(), hashlib.sha256).digest()
            frame = FRAMES[h[0] % len(FRAMES)]
            value = rw.pseudo_name(seed, 100000 + ci * 10 + j, taken)
            pairs = pack["memory_waves"][h[3] % (last + 1)]["pairs"]
            anchor = pairs[h[1] % len(pairs)]
            pid += 1
            pairs.append(
                {
                    "pair_id": f"dz{pid:04d}",
                    "session_id": anchor["session_id"],
                    "timestamp": anchor["timestamp"],
                    "prompt": frame.format(P=person, V=value, K=kind),
                    "response": "Noted.",
                }
            )
            # The decoy value is a distractor of this case: answering it is
            # wrong, and the grader only penalises declared distractors.
            c.setdefault("distractor_answers", [])
            c["distractor_answers"] = list(c["distractor_answers"] or []) + [value]
            n_added += 1
    return finish(pack, probe, out, n_added, skipped)


def finish(pack: dict, probe: str, out: str, n_added: int, skipped: int) -> int:
    for w in pack["memory_waves"]:
        w["pairs"].sort(key=lambda p: (p["timestamp"], p["pair_id"]))
    sk.dump(pack, out)
    rep = json.loads(
        subprocess.run(
            [probe, "validate", out], check=True, capture_output=True, text=True
        ).stdout
    )
    bad = set(rep.get("bad_cases") or [])
    if bad:
        pack["cases"] = [c for c in pack["cases"] if c["id"] not in bad]
        sk.dump(pack, out)
    print(
        json.dumps(
            {
                "decoys": n_added,
                "cases_without_frame": skipped,
                "issue_rules": rep.get("issue_rules"),
                "dropped": len(bad),
                "cases_after": len(pack["cases"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
