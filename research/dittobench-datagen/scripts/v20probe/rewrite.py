"""Scorer-side seeded surface rewriter (bench v20 prototype).

The rewriter runs after the generator, on the scorer, under the *secret*
season seed, so neither the generator's public source nor any public-seed
pack predicts the surface an agent sees. It never sees or edits a value:

1. Skeletonize every record prompt and question (skeleton.py): graded values,
   names and numbers become numbered slots {S0}, {S1}, ...
2. Realize each distinct skeleton through a paraphrase bank. In production
   the bank is a pinned model at temperature 0, prompted with
   HMAC(season_seed, skeleton) as a style key, and cached by digest. Here
   the bank is a JSON file produced offline. The pick among a skeleton's
   variants is HMAC(seed, skeleton) mod n, so the same seed reproduces the
   same pack byte for byte.
3. Rename person-like names with a seeded bijection onto pseudo-names drawn
   from the seed, applied to *every* field (records, question, gold,
   accepted forms, distractors, dump guard), so semantics are unchanged.
4. Verify. A paraphrase must keep the exact slot multiset and the polarity
   and change cues (structural checks below), or the original skeleton is
   kept. Then the production pack validator runs (v20probe validate); a case
   with any issue is dropped, never repaired by hand.

Usage:
  python3 rewrite.py skeletons OUT.json PACK.json [...]
  python3 rewrite.py apply SEED_HEX BANK.json V20PROBE_BIN PACK.json \
      OUT_PACK.json REPORT.json
"""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import re
import subprocess
import sys

import skeleton as sk

SLOT = re.compile(r"\{S\d+\}")

# Cue classes a paraphrase must preserve (presence, per class). Cheap guard
# against the two meaning flips that matter for memory gold: polarity and
# state change / ordering. Everything else is left to the production
# validator and the sampled LLM equivalence audit.
CUES = {
    # Polarity: a flip here inverts the fact. "without exception" is not one.
    "neg": re.compile(
        r"\b(not|no|never|none|nobody|nothing|cannot)\b|n't\b"
        r"|\bwithout(?! (exception|fail))\b",
        re.I,
    ),
    # State change: the words that decide which of two values is current.
    "change": re.compile(
        r"\b(no longer|any ?more|used to|stopped|quit|gave up|given up|switched"
        r"|from now on|instead|replac\w*|took over|taken over|handed (over|on)"
        r"|reissued|reshuffled|redid|in effect)\b",
        re.I,
    ),
    "before": re.compile(
        r"\b(before|earlier|prior|until|till|ahead of|in advance|by the time|first)\b",
        re.I,
    ),
    "after": re.compile(
        r"\b(?<!looking )(?<!look )(?<!looks )(after|later|since|then|latest"
        r"|last|most recent|following|afterwards?|subsequently|went on to|once)\b",
        re.I,
    ),
}


def cue_profile(text: str) -> dict[str, bool]:
    return {k: bool(rx.search(text)) for k, rx in CUES.items()}


def check_paraphrase(orig: str, para: str) -> str | None:
    """Return a failure reason or None when the paraphrase is structurally safe."""
    if collections.Counter(SLOT.findall(orig)) != collections.Counter(
        SLOT.findall(para)
    ):
        return "slots"
    a, b = cue_profile(orig), cue_profile(para)
    for k in ("neg",):
        if a[k] != b[k]:
            return "cue:" + k
    # A change/order cue may be reworded but not dropped or invented.
    for k in ("change", "before", "after"):
        if a[k] and not b[k]:
            return "cue_dropped:" + k
    if "{" in SLOT.sub("", para) or "}" in SLOT.sub("", para):
        return "stray_brace"
    # Unmasked names and quoted handles carry meaning (an alias, a nickname):
    # each must survive verbatim.
    for tok in kept_tokens(orig):
        if tok not in para:
            return "kept_token"
    return None


QUOTED = re.compile(r"(?<![A-Za-z])'[A-Za-z][^']{1,39}'(?![A-Za-z])")
MIDCAP = re.compile(r"(?<![.!?:]\s)(?<!^)\b[A-Z][a-z][A-Za-z\-]+\b")


def kept_tokens(text: str) -> set[str]:
    """Quoted handles and mid-sentence capitalised words (names, aliases)."""
    t = SLOT.sub("x", text)
    out = set(QUOTED.findall(t))
    for m in MIDCAP.finditer(t):
        prev = t[: m.start()].rstrip()
        if not prev or prev[-1] in '.!?:"(':
            continue
        if m.group(0) not in sk.COMMON_CAPS:
            out.add(m.group(0))
    return out


def hpick(seed: bytes, label: str, n: int) -> int:
    d = hmac.new(seed, label.encode("utf-8"), hashlib.sha256).digest()
    return int.from_bytes(d[:8], "big") % n


SYL_A = [
    "ka",
    "lo",
    "ve",
    "ri",
    "sa",
    "mo",
    "te",
    "nu",
    "da",
    "fi",
    "zo",
    "pe",
    "ha",
    "gu",
    "ly",
    "wen",
    "tor",
    "mar",
    "bel",
    "cas",
]
SYL_B = ["n", "r", "l", "s", "th", "x", "v", "m", "sk", "nd", "rk", "lt", ""]


def pseudo_name(seed: bytes, i: int, taken: set[str]) -> str:
    """Pronounceable capitalised pseudo-name, unique within the pack."""
    k = 0
    while True:
        h = hmac.new(seed, f"name/{i}/{k}".encode(), hashlib.sha256).digest()
        n = 2 + h[0] % 2
        s = (
            "".join(SYL_A[h[1 + j] % len(SYL_A)] for j in range(n))
            + SYL_B[h[5] % len(SYL_B)]
        )
        s = s.capitalize()
        if s not in taken and len(s) >= 4:
            taken.add(s)
            return s
        k += 1


def lowercase_vocab(pack: dict) -> set[str]:
    """Every word the pack uses in lower case anywhere (records, questions)."""
    texts = [c.get("question", "") for c in pack.get("cases", [])]
    for w in pack.get("memory_waves", []):
        for p in w.get("pairs", []):
            texts.append(p.get("prompt", ""))
            texts.append(p.get("response", ""))
    vocab: set[str] = set()
    for t in texts:
        vocab.update(m.group(0) for m in re.finditer(r"\b[a-z][a-z'\-]+\b", t))
    return vocab


def rename_map(pack: dict, seed: bytes) -> dict[str, str]:
    # Rename proper names only. A capitalised token whose lower-case form (or
    # plural) is an ordinary word in the pack is a kind word inside a name
    # ("Whitwick Snooker Hall" vs "which snooker halls"): renaming it would
    # cut the link between the question and its records, so it is kept.
    vocab = lowercase_vocab(pack)
    names = sorted(
        n
        for n in sk.pack_names(pack)
        if not (
            {n.lower(), n.lower() + "s", n.lower() + "es", n.lower().rstrip("s")}
            & vocab
        )
    )
    taken = set(sk.pack_names(pack))
    out = {}
    for i, n in enumerate(names):
        out[n] = pseudo_name(seed, i, taken)
    return out


def apply_rename(text: str, mapping: dict[str, str], rx: re.Pattern | None) -> str:
    if not text or rx is None:
        return text
    return rx.sub(lambda m: mapping[m.group(0)], text)


def realize(
    text: str,
    values: list[str],
    names: set[str],
    bank: dict[str, list[str]],
    seed: bytes,
    stats: collections.Counter,
) -> str:
    s = sk.skeletonize(text, values, names)
    variants = bank.get(s.text)
    if not variants:
        stats["no_variant"] += 1
        return text
    para = variants[hpick(seed, "realize/" + s.text, len(variants))]
    why = check_paraphrase(s.text, para)
    if why:
        stats["fallback_" + why] += 1
        return text
    stats["rewritten"] += 1
    return SLOT.sub(lambda m: s.slots[int(m.group(0)[2:-1])], para)


def file_sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def cmd_skeletons(out_path: str, paths: list[str]) -> int:
    uniq: dict[str, str] = {}
    for p in paths:
        pack = sk.load(p)
        for _, f, s in sk.record_skeletons(pack):
            if f == "prompt" and SLOT.search(s.text) or f == "prompt":
                uniq.setdefault(s.text, "record")
        for _, s in sk.question_skeletons(pack):
            uniq.setdefault(s.text, "question")
    rows = [{"kind": k, "skeleton": t} for t, k in uniq.items()]
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=0, ensure_ascii=False)
    kinds = collections.Counter(r["kind"] for r in rows)
    print(f"{len(rows)} unique skeletons {dict(kinds)}")
    return 0


def cmd_apply(
    seed_hex: str,
    bank_path: str,
    probe: str,
    in_path: str,
    out_path: str,
    report_path: str,
) -> int:
    seed = bytes.fromhex(seed_hex)
    pack = sk.load(in_path)
    with open(bank_path, encoding="utf-8") as f:
        bank = json.load(f)
    names = sk.pack_names(pack)
    vals = sk.pack_values(pack)
    stats: collections.Counter = collections.Counter()

    # 1-2. Realize records and questions through the bank (value-blind).
    for w in pack["memory_waves"]:
        for p in w["pairs"]:
            p["prompt"] = realize(p["prompt"], vals, names, bank, seed, stats)
    for c in pack["cases"]:
        c["question"] = realize(
            c["question"], sk.graded_values(c), names, bank, seed, stats
        )

    # 3. Seeded rename, consistently over every text field.
    mapping = rename_map(pack, seed)
    rx = (
        re.compile(
            r"\b("
            + "|".join(re.escape(n) for n in sorted(mapping, key=len, reverse=True))
            + r")\b"
        )
        if mapping
        else None
    )
    for w in pack["memory_waves"]:
        for p in w["pairs"]:
            p["prompt"] = apply_rename(p["prompt"], mapping, rx)
            p["response"] = apply_rename(p["response"], mapping, rx)
    for c in pack["cases"]:
        for k in ("question", "expected_answer", "forbidden_answer"):
            if isinstance(c.get(k), str):
                c[k] = apply_rename(c[k], mapping, rx)
        for k in ("answer_items", "accept_any", "distractor_answers", "dump_guard"):
            if isinstance(c.get(k), list):
                c[k] = [apply_rename(x, mapping, rx) for x in c[k]]

    # 4. Production validator; drop any case with an issue.
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(pack, f, ensure_ascii=False)
    rep = json.loads(
        subprocess.run(
            [probe, "validate", out_path], check=True, capture_output=True, text=True
        ).stdout
    )
    bad = set(rep.get("bad_cases") or [])
    n0 = len(pack["cases"])
    if bad:
        pack["cases"] = [c for c in pack["cases"] if c["id"] not in bad]
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(pack, f, ensure_ascii=False)
        rep2 = json.loads(
            subprocess.run(
                [probe, "validate", out_path],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
    else:
        rep2 = rep
    report = {
        "input": in_path,
        "renamed_names": len(mapping),
        "realize": dict(stats),
        "validator_issue_rules": rep.get("issue_rules"),
        "dropped_cases": sorted(bad),
        "cases_before": n0,
        "cases_after": len(pack["cases"]),
        "valid_after_drop": rep2.get("valid"),
        "residual_issue_rules": rep2.get("issue_rules"),
        "sha256": file_sha256(out_path),
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "realize",
                    "renamed_names",
                    "cases_before",
                    "cases_after",
                    "valid_after_drop",
                    "validator_issue_rules",
                )
            }
        )
    )
    return 0


def main(argv: list[str]) -> int:
    if argv[1] == "skeletons":
        return cmd_skeletons(argv[2], argv[3:])
    if argv[1] == "apply":
        return cmd_apply(*argv[2:8])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
