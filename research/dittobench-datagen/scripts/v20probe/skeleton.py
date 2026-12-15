"""Surface skeletons of challenge-pack text (bench v20 prototype).

A *skeleton* is a record or question with every slot value masked: graded
values (answers, accepted forms, distractors, dump-guard items), person-like
names, and numbers. What is left is the template wording a regex table keys
on. Two seeds of a fixed-template generator share most skeletons; a generator
whose structure is driven by the seed does not.

Masking is ordered and numbered ({S0}, {S1}, ...) so a paraphrased skeleton
can be re-filled exactly (rewrite.py) and checked for slot preservation.

Pure stdlib. Packs are untrusted data: this module only parses JSON text.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")
NUM = re.compile(r"(?<![A-Za-z])\d[\d,.:/\-]*\d|(?<![A-Za-z\d])\d(?![\d])")
CAP = re.compile(r"\b[A-Z][a-z][A-Za-z'\-]*(?:\s+[A-Z][a-z][A-Za-z'\-]*)*")

# Capitalised words that are ordinary sentence or calendar words, not names.
COMMON_CAPS = {
    "I",
    "A",
    "An",
    "The",
    "My",
    "Our",
    "We",
    "He",
    "She",
    "They",
    "It",
    "Its",
    "This",
    "That",
    "These",
    "Those",
    "There",
    "Here",
    "What",
    "Which",
    "Who",
    "Whom",
    "Whose",
    "When",
    "Where",
    "Why",
    "How",
    "Is",
    "Are",
    "Was",
    "Were",
    "Do",
    "Does",
    "Did",
    "Can",
    "Could",
    "Would",
    "Should",
    "Will",
    "Have",
    "Has",
    "Had",
    "Please",
    "Quick",
    "Remind",
    "Tell",
    "Give",
    "Just",
    "So",
    "And",
    "But",
    "Or",
    "If",
    "Also",
    "Yes",
    "No",
    "Not",
    "Ok",
    "Okay",
    "Oh",
    "Ha",
    "Good",
    "Great",
    "Nice",
    "Thanks",
    "Thank",
    "Sure",
    "Right",
    "Well",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
    "Today",
    "Tomorrow",
    "Yesterday",
    "After",
    "Before",
    "Since",
    "Until",
    "From",
    "For",
    "On",
    "In",
    "At",
    "By",
    "With",
    "As",
    "Of",
    "To",
    "Any",
    "Some",
    "All",
    "Every",
    "Each",
    "Last",
    "Next",
    "First",
    "Then",
    "Now",
    "Still",
    "Very",
    "Sounds",
    "That's",
    "It's",
    "I'm",
    "I've",
    "I'd",
    "I'll",
    "Let",
    "Let's",
    "Note",
    "Update",
    "Heads",
    "FYI",
    "Re",
    "Hey",
    "Hi",
    "Hello",
}


def graded_values(case: dict) -> list[str]:
    """Every string the grader or validator compares against for a case."""
    vals: list[str] = []
    for k in ("expected_answer", "forbidden_answer"):
        v = case.get(k)
        if isinstance(v, str) and v.strip():
            vals.append(v)
    for k in ("answer_items", "accept_any", "distractor_answers", "dump_guard"):
        for v in case.get(k) or []:
            if isinstance(v, str) and v.strip():
                vals.append(v)
    return vals


def pack_names(pack: dict) -> set[str]:
    """Person-like names in a pack: capitalised spans seen mid-sentence."""
    names: set[str] = set()
    texts = [c.get("question", "") for c in pack.get("cases", [])]
    for w in pack.get("memory_waves", []):
        for p in w.get("pairs", []):
            texts.append(p.get("prompt", ""))
            texts.append(p.get("response", ""))
    for t in texts:
        for m in CAP.finditer(t):
            start = m.start()
            # Skip a span that opens a sentence unless it is two+ words.
            prev = t[:start].rstrip()
            sentence_start = not prev or prev[-1] in ".!?\"'(:"
            span = m.group(0)
            parts = [p for p in span.split() if p not in COMMON_CAPS]
            if not parts:
                continue
            if sentence_start and len(parts) < 2:
                continue
            for p in parts:
                names.add(p)
    return names


@dataclass
class Skeleton:
    text: str
    slots: list[str] = field(default_factory=list)


def skeletonize(text: str, values: list[str], names: set[str]) -> Skeleton:
    """Mask values, names and numbers; return numbered skeleton + slot fills."""
    spans: list[tuple[int, int]] = []

    def taken(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in spans)

    low = text.lower()
    for v in sorted({v for v in values if len(v) >= 2}, key=len, reverse=True):
        lv = v.lower()
        i = 0
        while True:
            j = low.find(lv, i)
            if j < 0:
                break
            k = j + len(lv)
            # Whole-word boundary on both ends.
            left = j == 0 or not low[j - 1].isalnum()
            right = k == len(low) or not low[k].isalnum()
            if left and right and not taken(j, k):
                spans.append((j, k))
            i = k
    for m in WORD.finditer(text):
        if m.group(0) in names and not taken(m.start(), m.end()):
            spans.append((m.start(), m.end()))
    for m in NUM.finditer(text):
        if not taken(m.start(), m.end()):
            spans.append((m.start(), m.end()))
    spans.sort()
    out, slots, last = [], [], 0
    for s, e in spans:
        out.append(text[last:s])
        out.append(f"{{S{len(slots)}}}")
        slots.append(text[s:e])
        last = e
    out.append(text[last:])
    return Skeleton("".join(out), slots)


def template_key(sk: Skeleton) -> str:
    """Slot-number-free form used for grouping (all slots look alike)."""
    return re.sub(r"\{S\d+\}", "{S}", sk.text)


def pack_values(pack: dict) -> list[str]:
    vals: list[str] = []
    for c in pack.get("cases", []):
        vals.extend(graded_values(c))
    return vals


def record_skeletons(pack: dict) -> list[tuple[str, str, Skeleton]]:
    """(pair_id, field, skeleton) for every record prompt and response."""
    names = pack_names(pack)
    vals = pack_values(pack)
    out = []
    for w in pack.get("memory_waves", []):
        for p in w.get("pairs", []):
            for f in ("prompt", "response"):
                out.append((p["pair_id"], f, skeletonize(p.get(f, ""), vals, names)))
    return out


def question_skeletons(pack: dict) -> list[tuple[str, Skeleton]]:
    names = pack_names(pack)
    out = []
    for c in pack.get("cases", []):
        out.append((c["id"], skeletonize(c["question"], graded_values(c), names)))
    return out


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump(obj: object, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
